"""Read-only case discovery and private evidence staging for Argument Analysis."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
from collections import Counter
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Iterator

from .source_artifacts import export_source_artifacts


@dataclass(frozen=True)
class Variant:
    label: str
    comparison: str | None = None


VARIANTS = {
    "rb": Variant("Respondent’s Brief", "aob"),
    "aob": Variant("Appellant’s Opening Brief"),
    "motion": Variant("Opposing Motion"),
}
LEGACY_SELECTORS = {"reply": "rb", "respondent": "aob", "opposition": "motion"}
LEGACY_LABELS = {"reply": "Reply Brief Prep", "respondent": "Respondent’s Brief Prep",
                 "opposition": "Opposition to Dismissal"}
SELECTOR_ERROR = "Use one analysis selector with an absolute --case-dir, without --open-authority."
ROLES = {"aob": "appellant’s opening brief", "rb": "respondent’s brief", "motion": "opposing appellate motion"}
FEATURE_LABEL = "Scrutinize Arguments"
FILING_SIDES = {"own": "My filing", "opposing": "Opposing filing"}
OPENING_BRIEF_HINT = "Use a filename containing _AOB_ or the full title, such as Appellants_Opening_Brief.pdf."
CASE_NUMBER = re.compile(r"\b[A-H]\d{6}\b", re.I)
COVER_CASE = re.compile(r"\b([A-H])\s*[- ]?\s*(\d{6})\b", re.I)
ROLE_PATTERNS = {
    "aob": r"appellant(?:s|['’]s|s['’])?\s+opening\s+brief|opening\s+brief\s+(?:of|for)\s+(?:the\s+)?appellants?",
    "rb": r"respondent(?:s|['’]s|s['’])?\s+(?:answer(?:ing)?\s+)?brief|brief\s+(?:of|for)\s+(?:the\s+)?respondents?",
}
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
MAX_PDF_BYTES = 128 * 1024 * 1024
MAX_TEXT_BYTES = 32 * 1024 * 1024
MAX_RECORD_BYTES = 128 * 1024 * 1024
MAX_PDFS = 1000


class AnalysisError(ValueError):
    pass


def parse_selection(kind: str | None, legacy: str | None, case_dir: str | None,
                    authority: str | None) -> tuple[str, str, bool]:
    if ((kind is None) == (legacy is None) or not case_dir or not Path(case_dir).is_absolute()
            or authority is not None):
        raise AnalysisError(SELECTOR_ERROR)
    variant = kind if kind is not None else LEGACY_SELECTORS.get(legacy)
    if variant not in VARIANTS:
        raise AnalysisError(SELECTOR_ERROR)
    return variant, case_dir, legacy == "opposition"


@dataclass(frozen=True)
class PrepProvenance:
    kind: str
    case_number: str

    def __post_init__(self) -> None:
        if self.kind not in LEGACY_LABELS or not CASE_NUMBER.fullmatch(self.case_number) or not self.case_number.isupper():
            raise AnalysisError("Invalid legacy Brief Prep provenance.")

    @property
    def label(self) -> str:
        return f"Legacy Brief Prep · {self.case_number} · {LEGACY_LABELS[self.kind]}"

    def payload(self) -> dict[str, str]:
        return {"kind": self.kind, "case_number": self.case_number}

    @classmethod
    def from_payload(cls, value: object) -> PrepProvenance | None:
        if isinstance(value, dict):
            kind, case = value.get("kind"), value.get("case_number")
            if isinstance(kind, str) and isinstance(case, str):
                try:
                    return cls(kind, case)
                except AnalysisError:
                    pass
        return None


@dataclass(frozen=True)
class AnalysisProvenance:
    kind: str
    case_number: str
    target_sha256: str
    context_sha256: str | None = None
    target_side: str = "opposing"

    def __post_init__(self) -> None:
        if (self.kind not in VARIANTS or self.target_side not in FILING_SIDES
                or (self.kind == "motion" and self.target_side != "opposing")
                or not CASE_NUMBER.fullmatch(self.case_number)
                or not self.case_number.isupper()
                or (self.kind == "rb" and self.context_sha256 is None)
                or (self.kind == "aob" and self.context_sha256 is not None)
                or not re.fullmatch(r"[a-f0-9]{64}", self.target_sha256)
                or (self.context_sha256 is not None and not re.fullmatch(r"[a-f0-9]{64}", self.context_sha256))):
            raise AnalysisError("Invalid Argument Analysis provenance.")

    @property
    def label(self) -> str:
        return f"{self.case_number} · {VARIANTS[self.kind].label.rstrip('…')} · {FILING_SIDES[self.target_side]}"

    def payload(self) -> dict[str, str]:
        data = {"kind": self.kind, "case_number": self.case_number, "target_sha256": self.target_sha256}
        # Opposing was the original (implicit) mode; keep its existing answer IDs.
        if self.target_side != "opposing":
            data["target_side"] = self.target_side
        if self.context_sha256 is not None:
            data["context_sha256"] = self.context_sha256
        return data

    @classmethod
    def from_payload(cls, value: object) -> AnalysisProvenance | None:
        if isinstance(value, dict):
            kind, case, target, context = (value.get(key) for key in
                                          ("kind", "case_number", "target_sha256", "context_sha256"))
            side = value.get("target_side", "opposing")
            if (all(isinstance(v, str) for v in (kind, case, target, side))
                    and (context is None or isinstance(context, str))):
                try:
                    return cls(kind, case, target, context, side)
                except AnalysisError:
                    pass
        return None


@contextmanager
def _directory(base: int | None, path: Path) -> Iterator[int]:
    fd = os.open("/", DIR_FLAGS) if base is None else os.dup(base)
    try:
        for part in (path.parts[1:] if base is None else path.parts):
            child = os.open(part, DIR_FLAGS, dir_fd=fd)
            os.close(fd)
            fd = child
        yield fd
    finally:
        os.close(fd)


@dataclass(frozen=True)
class CaseRoot:
    path: Path
    identity: tuple[int, int]

    @contextmanager
    def open(self) -> Iterator[int]:
        with _directory(None, self.path) as fd:
            st = os.fstat(fd)
            if (st.st_dev, st.st_ino) != self.identity:
                raise AnalysisError("The selected case folder changed. Reopen Scrutinize Arguments and select the filing again.")
            yield fd


def validate_case_root(value: str | Path) -> CaseRoot:
    path = Path(value)
    if not path.is_absolute() or ".." in path.parts or len(path.parts) < 2 or path.anchor != "/":
        raise AnalysisError("Choose an absolute case folder without parent traversal.")
    try:
        with _directory(None, path) as fd:
            st = os.fstat(fd)
    except OSError as exc:
        raise AnalysisError("The selected case folder is unavailable or contains a symbolic link.") from exc
    return CaseRoot(path, (st.st_dev, st.st_ino))


def _confined(value: object) -> Path:
    if not isinstance(value, str) or not value:
        raise AnalysisError("Invalid relative evidence path.")
    path = Path(value)
    if path.is_absolute() or not path.parts or ".." in path.parts:
        raise AnalysisError("Invalid relative evidence path.")
    return path


@contextmanager
def _file(parent: int, path: Path, limit: int):
    path = _confined(path.as_posix())
    with _directory(parent, path.parent) as directory:
        fd = os.open(path.name, FILE_FLAGS, dir_fd=directory)
        with os.fdopen(fd, "rb") as handle:
            st = os.fstat(handle.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > limit:
                raise AnalysisError("Evidence is not a bounded, regular case file.")
            yield handle


def _read(parent: int, path: Path, limit: int) -> str:
    with _file(parent, path, limit) as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        raise AnalysisError("Evidence exceeds the text limit.")
    return data.decode("utf-8")


def _pdf_command(pdf: Path, *args: str) -> str:
    cmd = ["pdftotext", "-layout", "-enc", "UTF-8", *args, str(pdf), "-"]
    with tempfile.TemporaryFile(dir=pdf.parent) as output:
        subprocess.run(cmd, stdout=output, stderr=subprocess.DEVNULL, check=True, timeout=90)
        output.seek(0)
        data = output.read(MAX_TEXT_BYTES + 1)
    if len(data) > MAX_TEXT_BYTES:
        raise AnalysisError("The filing exceeds the extracted text limit.")
    return data.decode("utf-8")


def _pages(text: str) -> list[str]:
    pages = text.split("\f")
    return pages[:-1] if pages and pages[-1] == "" else pages


def _scanned_sheets(pdf: Path, text: str) -> set[int]:
    pages = _pages(text)
    sparse = {i for i, page in enumerate(pages) if sum(c.isalnum() for c in page) < 20}
    if not sparse:
        return set()
    result = subprocess.run(["pdfimages", "-list", str(pdf)], capture_output=True,
                            check=True, text=True, timeout=30)
    scanned = set()
    for line in result.stdout.splitlines()[2:]:
        fields = line.split()
        if len(fields) >= 5 and fields[0].isdigit() and int(fields[0]) - 1 in sparse:
            if fields[2] == "image" and min(int(fields[3]), int(fields[4])) >= 350:
                scanned.add(int(fields[0]) - 1)
    return scanned


def _fill_scanned_sheets(pdf: Path, native_text: str, scanned: set[int]) -> str:
    native, recovered = _pages(native_text), _pages(_local_ocr(pdf))
    if len(native) != len(recovered) or any(not recovered[index].strip() for index in scanned):
        raise AnalysisError("Local OCR did not recover every scanned sheet. Provide a searchable PDF copy.")
    return "".join((recovered[index] if index in scanned else text) + "\f"
                   for index, text in enumerate(native))


def _local_ocr(pdf: Path) -> str:
    # Maintained provisioning only. A standalone checkout need not have this sibling.
    helper = Path(__file__).resolve().parents[2] / "UvEnvironments" / "project-env"
    unavailable = AnalysisError("Local LightOnOCR is unavailable or failed. Provide a searchable PDF copy.")
    if not shutil.which("nvidia-smi") or not helper.is_file():
        raise unavailable
    state = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state")
    lock = state / "pi-lightonocr" / "ocr.lock"
    args = [str(helper), "run", "LightOnOCR"]
    try:
        status = subprocess.run(
            [*args, "python", "-B", "-m", "lightonocr.diagnostics", "status", str(lock)],
            capture_output=True, check=True, timeout=15,
        )
        if json.loads(status.stdout).get("available") is not True:
            raise unavailable
        env = {**os.environ, "LIGHTONOCR_SUPERVISED": "1"}
        with subprocess.Popen([*args, "lightonocr", str(pdf), "--page-breaks"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              env=env, start_new_session=True) as process:
            try:
                code = process.wait(timeout=900)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    os.killpg(process.pid, signal.SIGKILL)
                raise unavailable
        if code:
            raise unavailable
        with pdf.with_suffix(".txt").open("rb") as handle:
            data = handle.read(MAX_TEXT_BYTES + 1)
        if len(data) > MAX_TEXT_BYTES or not data.strip() or not data.endswith(b"\f"):
            raise unavailable
        return data.decode("utf-8")
    except (OSError, subprocess.SubprocessError, UnicodeError, json.JSONDecodeError) as exc:
        raise unavailable from exc


def _cover(text: str) -> tuple[str, str] | None:
    # Limit corroboration to front matter (not citations in the argument).
    pages = _pages(text)
    for page in pages[:2]:
        if re.search(r"\b(?:TABLE OF (?:CONTENTS|AUTHORITIES)|ARGUMENT\s*$)\b", page, re.I | re.M):
            break
        compact = " ".join(page.split())[:5500]
        numbers = {a.upper() + b for a, b in COVER_CASE.findall(compact)}
        if len(numbers) != 1:
            continue
        if re.search(r"\b(?:draft|not for filing|sample|proposed order)\b", compact, re.I):
            continue
        # A reference to a brief in a court notice is not the filing's title.
        # Keep titles on their own line(s), while allowing normal PDF line wraps.
        lines = [" ".join(line.split()) for line in page[:8000].splitlines()]
        headings = [line for line in lines if line]
        headings.extend(f"{first} {second}" for first, second in zip(lines, lines[1:]) if first and second)

        def has_title(pattern: str) -> bool:
            return any(re.fullmatch(rf"(?:amended\s+|corrected\s+)?(?:{pattern})", title, re.I)
                       for title in headings)

        roles = {role for role, pattern in ROLE_PATTERNS.items() if has_title(pattern)}
        for role, title, party in (("aob", "opening brief", "appellants?"),
                                   ("rb", "responding brief", "respondents?")):
            if (has_title(title)
                    and re.search(rf"\b(?:attorneys?|counsel) for (?:the )?{party}\b", compact, re.I)):
                roles.add(role)
        if len(roles) == 1 and not re.search(
                r"\b(?:reply brief|petition for rehearing|request for extension|joinder|proof of service only|"
                r"(?:opposition|response|reply)\s+(?:in support of|to))\b", compact, re.I):
            return next(iter(roles)), next(iter(numbers))
    return None


def _hints(path: Path) -> set[str]:
    name = re.sub(r"[_-]+", " ", path.stem.lower())
    patterns = {"rb": r"\brb\b|respondent.*brief", "motion": r"motion|dismiss|\bmtd\b"}
    roles = {role for role, pattern in patterns.items() if re.search(pattern, name)}
    if _opening_brief_filename(path):
        roles.add("aob")
    return roles


def _opening_brief_filename(path: Path) -> bool:
    # A service filing can include the actual brief's cover as an attachment.
    name = re.sub(r"[\s_.-]+", " ", path.stem.casefold())
    if re.search(r"\b(?:pos|proof of service)\b", name):
        return False
    return "_aob_" in path.stem.casefold() or bool(re.search(rf"\b(?:{ROLE_PATTERNS['aob']})\b", name))


def _draft(path: Path) -> bool:
    return bool(re.search(r"(?:^|[ /_.-])(?:draft\w*|working|template|sample)(?:$|[ /_.-])",
                          path.as_posix(), re.I))


def _rank(path: Path, cover: str) -> tuple[bool, bool]:
    archive = bool(re.search(r"(?:^|/)(?:archive\w*|old(?:[ _-].*)?|copies|prep|backups)(?:/|$)",
                             path.parent.as_posix(), re.I))
    filed = bool(re.search(r"\belectronically filed\b|\bfiled on\b", cover, re.I) or re.search(
        r"(?:^|[ /_.-])(?:filed|conformed|accepted)(?:$|[ /_.-])", path.as_posix(), re.I))
    return (not archive, filed)


_PARTY_ROLE = (r"(?:(?:plaintiff|defendant|petitioner|minor)\s+and\s+)?(?:co[- ]?)?"
               r"(?:appellants?|respondents?|petitioners?|real (?:party|parties) in interest|intervenors?|objectors?)")
_APPELLATE_HEADER = re.compile(
    r"^(?:(?:in |before )(?:the )?)?(?:the )?(?:california )?court of appeal(?:s)?(?:\s|$)", re.I,
)
_MOTION_TITLE = re.compile(
    r"(?:(?:amended|corrected|renewed) )?(?:(?P<owner>[^;:.]{1,100}?)[’']s )?"
    r"(?:(?:notice of motion and |notice and )(?P<combined>motion )|motion )"
    r"(?P<relief>(?:to|for) [\w][\w ,’'()/–-]{1,130})", re.I,
)
_OTHER_FILING = re.compile(
    r"^(?:(?:[^;:.]{1,100}?)[’']s )?(?:(?:notice of (?:hearing|ruling|entry)|"
    r"(?:reply|opposition|response|objection) (?:in support of|to|re)|"
    r"(?:proposed )?order(?:\s|$)|(?:opening|reply|answering|respondent[’']s) brief\b|"
    r"(?:petition|joinder|memorandum in support of)\b)|proof of service$|notice of motion$)", re.I,
)


def _opening_brief_author(text: str, case_number: str) -> str:
    for page in _pages(text)[:2]:
        if _cover(page) != ("aob", case_number):
            continue
        named, caption = set(), set()
        for line in page[:8000].splitlines():
            line = " ".join(line.split())
            if match := re.fullmatch(r"(?:attorneys?|counsel) for (.{2,100}), (?:co[- ]?)?appellants?\.?", line, re.I):
                named.add(match[1])
            elif match := re.fullmatch(r"([^:;]{2,100}), (?:(?:defendant|petitioner|minor) and )?(?:co[- ]?)?appellant\.?", line, re.I):
                caption.add(match[1])
        authors = named or caption
        if len(authors) == 1:
            return next(iter(authors))
    return ""


def _motion_cover(text: str) -> tuple[str, str, str, bool] | None:
    # Corroborate all three elements on a bounded appellate title page. Never
    # recover a candidate from a filename, prose occurrence or caption alone.
    for page in _pages(text)[:2]:
        lines = [" ".join(line.split()) for line in page[:8000].splitlines() if line.strip()]
        front = "\n".join(lines)
        if re.search(r"\b(?:table of (?:contents|authorities)|not for filing|draft|proposed order)\b", front, re.I):
            break
        if not any(_APPELLATE_HEADER.match(line) for line in lines):
            continue
        numbers = {a.upper() + b for a, b in COVER_CASE.findall(front)}
        if len(numbers) != 1:
            continue
        # Find isolated titles including ordinary line wraps. Do not attach
        # extra prose to a line that already forms a complete motion title.
        if any(_OTHER_FILING.match(line) for line in lines):
            break
        titles = []
        for i, line in enumerate(lines):
            heading = line
            if re.search(r"(?:[’']s|\bmotion|\bto|\bfor|\band)\Z", line, re.I) and i + 1 < len(lines):
                heading += " " + lines[i + 1]
            match = _MOTION_TITLE.fullmatch(heading)
            if match and not re.search(r"\b(?:was|were|will be|is hereby|has been) (?:filed|heard|granted|denied)\b",
                                       heading, re.I):
                titles.append((heading, match))
        if not titles:
            continue
        # A wrapped possessive title may also match on its second line.
        heading, match = titles[0]
        if any(not heading.casefold().endswith(title.casefold()) for title, _ in titles[1:]):
            continue
        owner = (match["owner"] or "").strip()
        bylines = []
        captions: dict[str, set[str]] = {}
        for line in lines:
            counsel = re.fullmatch(r"(?:attorneys?|counsel) for (?:the )?(.{2,120})", line, re.I)
            caption = re.fullmatch(rf"([^:;]{{2,90}}),\s*({_PARTY_ROLE})\.?", line, re.I)
            if counsel:
                bylines.append(counsel[1].rstrip("."))
            elif caption:
                captions.setdefault(caption[2].casefold(), set()).add(caption[1])
        role = owner.casefold() if re.fullmatch(_PARTY_ROLE, owner, re.I) else ""
        filer = owner if owner and not role else ""
        if len({line.casefold() for line in bylines}) > 1:
            continue
        if bylines:
            byline = bylines[0]
            named = re.fullmatch(rf"([^:;]{{2,90}}),\s*({_PARTY_ROLE})", byline, re.I)
            by_role = named[2].casefold() if named else byline.casefold() if re.fullmatch(_PARTY_ROLE, byline, re.I) else ""
            by_name = named[1] if named else "" if by_role else byline
            if ((role and by_role and role != by_role)
                    or (filer and by_name and filer.casefold() != by_name.casefold())):
                continue
            role, filer = role or by_role, filer or by_name
        if role and not filer:
            names = captions.get(role, set())
            # Role-only bylines cannot distinguish co-parties or generic roles.
            if len(names) != 1 or role.endswith("s"):
                continue
            filer = next(iter(names))
        if not filer:
            continue
        if not role:
            named_roles = {key for key, names in captions.items() if any(n.casefold() == filer.casefold() for n in names)}
            if len(named_roles) == 1:
                role = next(iter(named_roles))
        restriction = bool(re.fullmatch(r"(?:(?:plaintiff|defendant|petitioner|minor) and )?respondent", role)
                           and re.fullmatch(r"to dismiss(?: (?:the )?appeal)?", match["relief"], re.I))
        return next(iter(numbers)), heading, f"{filer} ({role})" if role else filer, restriction
    return None


@dataclass(frozen=True)
class Filing:
    role: str
    case_number: str
    path: Path
    sha256: str
    signature: tuple[int, ...]
    rank: tuple[bool, bool]
    title: str
    filer: str = ""
    legacy_dismissal: bool = False


@dataclass(frozen=True)
class Discovery:
    kind: str
    case_number: str | None
    choices: dict[str, tuple[Filing, ...]]
    allow_ocr: bool
    legacy_dismissal: bool = False
    notice: str = ""
    target_side: str = "opposing"

    def with_motion(self, filing: Filing) -> Discovery:
        motions = (filing, *(f for f in self.choices.get("motion", ()) if f.sha256 != filing.sha256))
        return replace(self, choices={**self.choices, "motion": motions}, notice="")


def _signature(st: os.stat_result) -> tuple[int, ...]:
    return (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)


def _copy_pdf(root: int, relative: Path, dest: Path) -> tuple[str, tuple[int, ...]]:
    digest = hashlib.sha256()
    with _file(root, relative, MAX_PDF_BYTES) as source, dest.open("xb") as copy:
        signature = _signature(os.fstat(source.fileno()))
        size = 0
        while data := source.read(1024 * 1024):
            size += len(data)
            if size > MAX_PDF_BYTES:
                raise AnalysisError("Filing PDF exceeds the size limit.")
            digest.update(data)
            copy.write(data)
        if signature != _signature(os.fstat(source.fileno())) or size != signature[2]:
            raise AnalysisError("The filing changed while being read.")
    return digest.hexdigest(), signature


def _inspect(root: int, relative: Path, work: Path, roles: set[str], allow_ocr: bool,
             expected: str | None, *, manual: bool = False) -> Filing | None:
    if not _opening_brief_filename(relative):
        roles = roles - {"aob"}
    if not roles:
        return None
    with tempfile.TemporaryDirectory(prefix="filing-", dir=work) as temp:
        pdf = Path(temp) / "filing.pdf"
        digest, signature = _copy_pdf(root, relative, pdf)
        cover = _pdf_command(pdf, "-l", "2")

        def identify(text: str) -> Filing | None:
            if (identity := _cover(text)) and identity[0] in roles:
                role, number = identity
                author = _opening_brief_author(text, number) if role == "aob" else ""
                return Filing(role, number, relative, digest, signature, _rank(relative, text[:5500]),
                              VARIANTS[role].label, author)
            if "motion" in roles and (motion := _motion_cover(text)):
                number, title, filer, dismissal = motion
                return Filing("motion", number, relative, digest, signature, _rank(relative, text[:5500]),
                              title, filer, dismissal)
            return None

        filing = identify(cover)
        full_text = None
        if filing is None and (manual or _hints(relative) & roles) and _scanned_sheets(pdf, cover):
            if not allow_ocr:
                raise AnalysisError("The cover is scanned. Provide a searchable PDF or enable local OCR in Lens.")
            native = _pdf_command(pdf)
            full_text = _fill_scanned_sheets(pdf, native, _scanned_sheets(pdf, native))
            filing = identify(full_text)
        if filing and expected and filing.case_number != expected:
            raise AnalysisError(f"Cover identifies a different appeal ({filing.case_number}).")
        if filing and filing.role == "motion" and _COMBINED_MOTION.search(filing.title) and not _ACTUAL_MOTION.search(cover):
            if full_text is None:
                full_text = _filing_text(pdf, allow_ocr)[0]
            if not _ACTUAL_MOTION.search(full_text):
                raise AnalysisError("The combined title was verified, but an actual request for relief beyond the notice was not.")
        return filing


_COMBINED_MOTION = re.compile(r"\bnotice (?:of motion )?and motion\b", re.I)
_ACTUAL_MOTION = re.compile(r"\b(?:hereby )?(?:moves?|requests?|apply|applies)\s+(?:(?:this|the)\s+court\s+)?"
                            r"(?:to|for|that)\b|\bmotion is based on\b", re.I)
_FILE_ERRORS = (OSError, UnicodeError, AnalysisError, subprocess.SubprocessError)


def _failure(exc: Exception) -> str:
    return str(exc) if isinstance(exc, AnalysisError) else "Unreadable PDF or text extraction failed."


def _scan_filings(case: CaseRoot, workspace: Path, roles: set[str], allow_ocr: bool
                  ) -> tuple[str | None, list[Filing], dict[str, list[str]]]:
    root_numbers = {n.upper() for n in CASE_NUMBER.findall(case.path.name.replace("_", " "))}
    if len(root_numbers) > 1:
        raise AnalysisError("The selected folder names more than one appeal. Choose a single case folder.")
    expected = next(iter(root_numbers), None)
    filings: list[Filing] = []
    issues: dict[str, list[str]] = {role: [] for role in roles}
    count = 0
    if not shutil.which("pdftotext") or not shutil.which("pdfimages"):
        raise AnalysisError(f"{FEATURE_LABEL} requires Poppler’s pdftotext and pdfimages commands.")
    with case.open() as fd:
        for base, dirs, names, _walk_fd in os.fwalk(".", dir_fd=fd, follow_symlinks=False):
            parent = Path(base)
            dirs[:] = sorted(d for d in dirs if not d.startswith(".") and parent / d != Path("0_record/case_bundle"))
            for name in sorted(names):
                relative = parent / name
                if relative.suffix.lower() != ".pdf" or name.startswith(".") or _draft(relative):
                    continue
                count += 1
                if count > MAX_PDFS:
                    raise AnalysisError("Too many PDFs in this folder. Choose a narrower case folder.")
                hints = _hints(relative) & roles
                try:
                    filing = _inspect(fd, relative, workspace, roles, allow_ocr, expected)
                    if filing is not None:
                        filings.append(filing)
                    elif hints:
                        raise AnalysisError("The cover does not corroborate the appeal, filing title and filer.")
                except _FILE_ERRORS as exc:
                    for role in hints:
                        issues[role].append(f"{relative}: {_failure(exc)}")
    return expected, filings, issues


def _case_number(expected: str | None, filings: list[Filing], anchor_roles: set[str]) -> str | None:
    # A motion alone is not an independent anchor for its own appeal number.
    anchors = {f.case_number for f in filings if f.role in anchor_roles}
    if expected is None and len(anchors) > 1:
        raise AnalysisError("Filing covers identify different appeals. Choose a folder for one appeal.")
    return expected or next(iter(anchors), None)


def _unique_filings(candidates: list[Filing]) -> tuple[Filing, ...]:
    unique: dict[str, Filing] = {}
    for filing in sorted(candidates, key=lambda f: (not f.rank[0], not f.rank[1], len(f.path.parts),
                                                   f.path.as_posix().casefold())):
        unique.setdefault(filing.sha256, filing)
    return tuple(unique.values())


@dataclass(frozen=True)
class FilingCatalog:
    case_number: str | None
    targets: tuple[Filing, ...]
    openings: tuple[Filing, ...]
    allow_ocr: bool = False
    motion_only: bool = False
    legacy_dismissal: bool = False
    notice: str = ""

    @classmethod
    def for_motion_request(cls, discovery: Discovery) -> FilingCatalog:
        return cls(discovery.case_number, discovery.choices.get("motion", ()), discovery.choices.get("aob", ()),
                   discovery.allow_ocr, True, discovery.legacy_dismissal, discovery.notice)

    def with_filing(self, filing: Filing) -> FilingCatalog:
        targets = _unique_filings([filing, *(f for f in self.targets if f.sha256 != filing.sha256)])
        openings = self.openings
        if filing.role == "aob":
            openings = _unique_filings([filing, *(f for f in self.openings if f.sha256 != filing.sha256)])
        return replace(self, targets=targets, openings=openings, notice="")

    def contexts_for(self, target: Filing) -> tuple[Filing, ...]:
        if target.role == "rb":
            return self.openings
        if target.role == "motion":
            return tuple(f for f in self.openings if f.filer)
        return ()

    def selection(self, target: Filing, opening: Filing | None, *,
                  target_side: str) -> tuple[Discovery, dict[str, Filing]]:
        if not any(target is f for f in self.targets):
            raise AnalysisError("Choose a verified filing from this list.")
        if target_side not in FILING_SIDES or (target.role == "motion" and target_side != "opposing"):
            raise AnalysisError("Choose whose filing this is.")
        contexts = self.contexts_for(target)
        if ((target.role == "rb" and opening is None)
                or (opening is not None and not any(opening is f for f in contexts))):
            raise AnalysisError("Choose the verified opening brief for comparison.")
        chosen = {target.role: target}
        if opening is not None:
            chosen["aob"] = opening
        return (Discovery(target.role, self.case_number, {role: (f,) for role, f in chosen.items()},
                          self.allow_ocr, self.legacy_dismissal, target_side=target_side), chosen)


def discover_catalog(case: CaseRoot, workspace: Path, *, allow_ocr: bool = False) -> FilingCatalog:
    expected, filings, issues = _scan_filings(case, workspace, set(VARIANTS), allow_ocr)
    number = _case_number(expected, filings, {"aob", "rb"})
    targets = _unique_filings([f for f in filings if f.case_number == number])
    notice = ""
    if not targets:
        notice = "No verified appellate briefs or motions found."
        if number is None:
            notice += " The case folder or a verified brief must identify the appeal."
    details = tuple(dict.fromkeys(line for role in ("motion", "rb", "aob") for line in issues[role]
                                  if not targets or (allow_ocr and "OCR" in line)))[:2]
    if details:
        notice = (notice or "Choose the filing to analyze.") + "\n" + "\n".join(details)
    return FilingCatalog(number, targets, tuple(f for f in targets if f.role == "aob"), allow_ocr, notice=notice)


def discover(case: CaseRoot, kind: str, workspace: Path, *, allow_ocr: bool = False,
             legacy_dismissal: bool = False) -> Discovery:
    variant = VARIANTS[kind]
    required = (kind,) + ((variant.comparison,) if variant.comparison else ())
    roles = {"motion", "aob"} if kind == "motion" else set(required)
    expected, filings, issues = _scan_filings(case, workspace, roles, allow_ocr)
    if legacy_dismissal:
        filings = [f for f in filings if f.role != "motion" or f.legacy_dismissal]
    number = _case_number(expected, filings, set(required) if kind != "motion" else {"aob"})
    choices: dict[str, tuple[Filing, ...]] = {}
    notice = ""
    for role in (*required, *(("aob",) if kind == "motion" else ())):
        candidates = [f for f in filings if f.role == role and f.case_number == number
                      and (role in required or f.filer)]
        if not candidates:
            detail = "\n" + "\n".join(issues[role][:4]) if issues[role] else ""
            if role == "motion":
                label = "respondent motion to dismiss" if legacy_dismissal else "opposing appellate motion"
                notice = f"No verified {label} was found.{detail}"
                if number is None:
                    notice += " The case folder or a verified opening brief must identify the appeal number."
            elif role in required:
                hint = f" {OPENING_BRIEF_HINT}" if role == "aob" else ""
                raise AnalysisError(f"{FEATURE_LABEL} needs the {ROLES[role]} for this appeal. No verified filing found.{hint}{detail}")
            continue
        if role != "motion" and role in required:
            best = max(f.rank for f in candidates)
            candidates = [f for f in candidates if f.rank == best]
        choices[role] = _unique_filings(candidates)
    return Discovery(kind, number, choices, allow_ocr, legacy_dismissal, notice)


def inspect_motion(case: CaseRoot, discovery: Discovery, path: Path, workspace: Path) -> Filing:
    return _inspect_selected(case, FilingCatalog.for_motion_request(discovery), path, workspace)


def inspect_filing(case: CaseRoot, catalog: FilingCatalog, path: Path, workspace: Path) -> Filing:
    return _inspect_selected(case, catalog, path, workspace)


def _inspect_selected(case: CaseRoot, catalog: FilingCatalog, path: Path, workspace: Path) -> Filing:
    if catalog.case_number is None:
        raise AnalysisError("Cannot verify the filing without a corroborated case appeal number.")
    roles = {"motion"} if catalog.motion_only else set(VARIANTS)
    try:
        relative = _confined(path.relative_to(case.path).as_posix())
    except ValueError as exc:
        raise AnalysisError("Choose a PDF inside the pinned case folder.") from exc
    if relative.suffix.lower() != ".pdf" or _draft(relative) or any(p.startswith(".") for p in relative.parts):
        raise AnalysisError("Choose an operative appellate filing PDF, not a draft or hidden file.")
    with case.open() as root:
        try:
            filing = _inspect(root, relative, workspace, roles, catalog.allow_ocr,
                              catalog.case_number, manual=True)
        except _FILE_ERRORS as exc:
            raise AnalysisError(_failure(exc)) from exc
    if filing is None:
        hint = (f" Choose the opening brief itself, not a proof of service. {OPENING_BRIEF_HINT}"
                if not catalog.motion_only and not _opening_brief_filename(relative) else "")
        raise AnalysisError("Could not verify an appellate filing title, appeal number and (for a motion) the filer on the cover."
                            + hint)
    if catalog.legacy_dismissal and not filing.legacy_dismissal:
        raise AnalysisError("This legacy request is limited to a respondent’s motion to dismiss the appeal.")
    return filing


def _extract(root: int, selected: Filing, workspace: Path, allow_ocr: bool) -> tuple[str, bool]:
    try:
        with tempfile.TemporaryDirectory(prefix="filing-", dir=workspace) as temp:
            pdf = Path(temp) / "filing.pdf"
            if _copy_pdf(root, selected.path, pdf) != (selected.sha256, selected.signature):
                raise AnalysisError("The selected filing changed or was replaced. Reopen Scrutinize Arguments and select the filing again.")
            text, ocr = _filing_text(pdf, allow_ocr)
            if selected.role == "motion":
                body = any(sum(c.isalnum() for c in sheet) >= 20 for sheet in _pages(text)[1:])
                if (_COMBINED_MOTION.search(selected.title) or not body) and not _ACTUAL_MOTION.search(text):
                    raise AnalysisError("The cover was verified, but the actual motion and request for relief could not be confirmed.")
            return text, ocr
    except _FILE_ERRORS as exc:
        raise AnalysisError(f"Cannot read the selected {ROLES[selected.role]} in full ({selected.path}): {_failure(exc)}") from exc


def _filing_text(pdf: Path, allow_ocr: bool) -> tuple[str, bool]:
    text = _pdf_command(pdf)
    scanned = _scanned_sheets(pdf, text)
    if scanned:
        if not allow_ocr:
            raise AnalysisError("Some filing sheets are scanned. Provide a searchable PDF or enable local OCR in Lens.")
        text = _fill_scanned_sheets(pdf, text, scanned)
    if not text.strip() or not text.endswith("\f"):
        raise AnalysisError("Full filing text could not be extracted with page boundaries.")
    return text, bool(scanned)


_RECORD_FILES = {
    "transcript_page_numbers": "artifacts/transcript_page_numbers.json",
    "transcript_page_number_series": "artifacts/transcript_page_number_series.md",
    "toc": "artifacts/toc.txt",
    "hearing_boundaries": "artifacts/hearing_boundaries.json",
    "report_boundaries": "artifacts/report_boundaries.json",
    **{key: f"artifacts/{key}.txt" for key in (
        "raw_hearings", "optimized_hearings", "raw_reports", "optimized_reports",
    )},
}
_PAGE_NAME = re.compile(r"\d{4,7}\.txt\Z")
_LABEL = re.compile(r"(?:\d+)?[ACS]?(?:RT|CT) \d+|(?:\d+)?AR \d+")


def _record_input(fd: int, value: object, default: str, *, allowed: tuple[str, ...]) -> str:
    for candidate in dict.fromkeys((value if isinstance(value, str) else default, default)):
        try:
            path = _confined(candidate)
            if path.name not in allowed or path.parts[0] != "artifacts":
                continue
            return _read(fd, path, 24 * 1024 * 1024)
        except (OSError, ValueError):
            continue
    return ""


def _stage_record(fd: int, workspace: Path) -> dict:
    dest = workspace / "record"
    dest.mkdir(mode=0o700)
    try:
        raw = json.loads(_read(fd, Path("manifest.json"), 2 * 1024 * 1024))
        config = raw.get("files", {}) if isinstance(raw, dict) else {}
        if not isinstance(config, dict):
            config = {}
    except (OSError, ValueError):
        config = {}
    artifacts = {}
    for key, default in _RECORD_FILES.items():
        value = config.get(key)
        # Same-purpose names only; never expose config or arbitrary manifest paths.
        text = _record_input(fd, value, default, allowed=(Path(default).name,))
        if text:
            artifacts[key] = text
    page_map = artifacts.pop("transcript_page_numbers", "")
    sources = {}
    for key, text in artifacts.items():
        exported = export_source_artifacts({"text": text}, dest / key, workspace=workspace)
        sources[key] = str(Path(exported["manifest_path"]).relative_to(workspace))
    page_dir = dest / "text_pages"
    page_dir.mkdir(mode=0o700)
    available: set[str] = set()
    size = omitted = 0
    try:
        with _directory(fd, Path("text_pages")) as pages_fd:
            for name in sorted(os.listdir(pages_fd)):
                if not _PAGE_NAME.fullmatch(name):
                    continue
                try:
                    text = _read(pages_fd, Path(name), 512 * 1024)
                    byte_count = len(text.encode("utf-8"))
                    if not text.strip() or size + byte_count > MAX_RECORD_BYTES or len(available) >= 16000:
                        omitted += 1
                        continue
                    (page_dir / name).write_text(text, encoding="utf-8")
                    available.add(name)
                    size += byte_count
                except (OSError, ValueError):
                    omitted += 1
    except OSError:
        pass
    entries = []
    schema_valid = False
    try:
        raw_map = json.loads(page_map)
        if (isinstance(raw_map, dict) and raw_map.get("schema_version") == 2
                and isinstance(raw_map.get("entries"), list)):
            schema_valid = True
            entry_count = len(raw_map["entries"])
            entries = [entry for entry in raw_map["entries"] if isinstance(entry, dict)]
    except ValueError:
        pass
    labels = Counter(e.get("citation_label") for e in entries if isinstance(e.get("citation_label"), str))
    files = Counter(e.get("file_name") for e in entries if isinstance(e.get("file_name"), str))
    verified = []
    for entry in entries:
        label, name = entry.get("citation_label"), entry.get("file_name")
        confidence = entry.get("confidence")
        reliable = confidence in ("high", "medium") or (confidence == "manual" and entry.get("method") == "manual_audit")
        if (entry.get("status") == "selected" and reliable
                and isinstance(label, str) and _LABEL.fullmatch(label)
                and isinstance(name, str) and name in available and labels[label] == files[name] == 1):
            verified.append(f"{label}\ttext_pages/{name}\n")
    if verified:
        exported = export_source_artifacts({"text": "".join(verified), "schema_version": 2,
                                            "columns": ["citation_label", "path relative to record/"]},
                                           dest / "selected_page_map", workspace=workspace)
        sources["selected_page_map"] = str(Path(exported["manifest_path"]).relative_to(workspace))
    return {"bundle_available": True, "scope": "Staged evidence only; not the entire appellate record.",
            "sources": sources, "text_pages": "record/text_pages/" if available else None,
            "page_map_status": "usable" if verified else "no_usable_entries" if schema_valid else "unavailable",
            "mapped_pages": len(verified), "page_count": len(available),
            "unmapped_or_ambiguous_pages": max(entry_count if schema_valid else 0, len(available)) - len(verified),
            "omitted_text_pages": omitted}


@dataclass(frozen=True)
class StagedEvidence:
    manifest: Path
    provenance: AnalysisProvenance
    filings: tuple[dict, ...]


def stage_evidence(case: CaseRoot, discovery: Discovery, chosen: dict[str, Filing], workspace: Path,
                   *, opposing_filer: str | None = None) -> StagedEvidence:
    kind = discovery.kind
    contexts = {"rb": "comparison", "motion": "context"}
    required = {kind, "aob"} if kind == "rb" else {kind}
    allowed = required | ({"aob"} if kind == "motion" else set())
    if not required <= chosen.keys() <= allowed or discovery.case_number is None:
        raise AnalysisError("Select all required verified filings for this appeal.")
    for role, selected in chosen.items():
        if (selected.role != role or selected.case_number != discovery.case_number
                or not any(selected is option for option in discovery.choices.get(role, ()))):
            raise AnalysisError(f"Select a verified {ROLES[role]} from this appeal.")
    target = chosen[kind]
    context = chosen.get("aob") if kind != "aob" else None
    if kind == "motion" and (not target.filer or opposing_filer != target.filer
                             or (discovery.legacy_dismissal and not target.legacy_dismissal)):
        raise AnalysisError("Select a verified motion and confirm its identified filer is opposing.")
    provenance = AnalysisProvenance(kind, discovery.case_number, target.sha256, context.sha256 if context else None,
                                    discovery.target_side)
    record: dict = {"bundle_available": False, "page_map_status": "unavailable", "mapped_pages": 0,
                    "page_count": 0, "unmapped_or_ambiguous_pages": None, "omitted_text_pages": None,
                    "note": "No confined record bundle was available."}
    files = []
    with case.open() as root, ExitStack() as directories:
        # Verify and extract every selected filing before exporting any of them.
        extracted = [(f, *_extract(root, f, workspace, discovery.allow_ocr))
                     for f in (target, context) if f is not None]
        for selected, text, ocr in extracted:
            role = selected.role
            artifact = export_source_artifacts(
                {"text": text, "case_relative_path": selected.path.as_posix(), "ocr": ocr,
                 "page_boundary": "form feed (U+000C) separates PDF sheets, not verified pinpoints"},
                workspace / role, workspace=workspace,
            )
            side = (discovery.target_side if selected is target else
                    "unspecified" if kind == "motion" else
                    "opposing" if discovery.target_side == "own" else "own")
            files.append({"role": role, "use": "target" if selected is target else contexts[kind], "side": side,
                          "title": selected.title, "author": selected.filer or ("appellant" if role == "aob" else "respondent"),
                          "source": selected.path.as_posix(), "ocr": ocr,
                          "parts": str(Path(artifact["manifest_path"]).relative_to(workspace))})
        try:
            fd = directories.enter_context(_directory(root, Path("0_record/case_bundle")))
        except OSError:
            pass  # Missing, unreadable or linked optional record bundle.
        else:
            record = _stage_record(fd, workspace)
    manifest = workspace / "argument-analysis-manifest.json"
    manifest.write_text(json.dumps({"kind": kind, "case_number": discovery.case_number,
                                    "filings": files, "record": record},
                                   ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return StagedEvidence(manifest, provenance, tuple(files))
