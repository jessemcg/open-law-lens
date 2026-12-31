from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from open_law_lens.cache import JsonCache
from open_law_lens.library import SCHEMA_VERSION, CaseLibrary, opinion_display_text
from open_law_lens.reader_highlights import ReaderHighlight


B_D_TEXT = """110 Cal.App.5th 1132 (2025)

B.D., Petitioner,

v.

THE SUPERIOR COURT OF CONTRA COSTA COUNTY, Respondent;

No. A172485.

OPINION
"""


class LibraryTests(unittest.TestCase):
    def test_only_structured_html_retains_translated_heading_evidence(self):
        html = ('<p>😀 ( space) &quot;\'quoted\'&quot;</p><h3>Heading</h3>'
                '<blockquote><p><b>A. Example</b></p></blockquote><ul><li>List</li></ul>')
        display = opinion_display_text({'html': html})
        hints = display.heading_evidence
        self.assertEqual(hints.text, display.text)
        self.assertEqual([(tag, display.text[a:b]) for tag, a, b in hints.ranges], [
            ('h3', 'Heading'), ('b', 'A. Example'), ('exclude', 'A. Example'),
            ('exclude', 'List'), ('exclude', 'List')])
        for raw in ('<pre>' + html + '</pre>', html + '<em>broken'):
            self.assertIsNone(opinion_display_text({'html': raw}).heading_evidence)
        self.assertIsNone(opinion_display_text({'html': html, 'formatting_mode': 'basic_external_html'}).heading_evidence)

    def test_ensure_drops_legacy_statute_and_rule_tables(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "library.sqlite3"
            library = CaseLibrary(db_path)
            library.ensure()
            with library.connection() as conn:
                conn.executescript(
                    """
                    CREATE TABLE statutes (statute_id TEXT PRIMARY KEY);
                    CREATE TABLE statute_aliases (normalized_citation TEXT PRIMARY KEY);
                    CREATE TABLE rules (rule_id TEXT PRIMARY KEY);
                    CREATE TABLE rule_aliases (normalized_citation TEXT PRIMARY KEY);
                    INSERT INTO statutes(statute_id) VALUES ('WIC:300');
                    INSERT INTO rules(rule_id) VALUES ('CRC:8.11');
                    """
                )
                # A database that still contains legacy tables comes from an
                # older schema version, so make the stored version stale to
                # match that state; ensure()'s fast path skips all writes
                # while the schema and every migration marker are current.
                conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
                    (str(int(SCHEMA_VERSION) - 1),),
                )

            library.ensure()

            with library.connection() as conn:
                rows = conn.execute(
                    """
                    SELECT name FROM sqlite_master
                    WHERE type = 'table'
                    AND name IN ('statutes', 'statute_aliases', 'rules', 'rule_aliases')
                    """
                ).fetchall()
            self.assertEqual(rows, [])

            library.upsert_cluster(
                {
                    "id": 42,
                    "case_name": "Example v. State",
                    "citations": [{"volume": 1, "reporter": "Cal.", "page": 2}],
                }
            )
            self.assertEqual(library.list_case_entries()[0]["cluster_id"], "42")

    def test_ensure_skips_writes_when_schema_current(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "library.sqlite3"
            library = CaseLibrary(db_path)
            library.ensure()

            # Hold the database write lock from a second connection, the way
            # a parallel CLI startup would. Readers stay allowed in rollback
            # journal mode, so a fully-current ensure() must succeed without
            # attempting any write; before the read-only fast path it raised
            # sqlite3.OperationalError: database is locked.
            lock_conn = sqlite3.connect(db_path)
            try:
                lock_conn.execute("BEGIN IMMEDIATE")
                library.ensure()
                lock_conn.execute("ROLLBACK")
            finally:
                lock_conn.close()

    def test_ensure_reruns_migrations_when_schema_version_stale(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "library.sqlite3"
            library = CaseLibrary(db_path)
            library.ensure()
            with library.connection() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES ('schema_version', ?)",
                    (str(int(SCHEMA_VERSION) - 1),),
                )

            library.ensure()

            with library.connection() as conn:
                row = conn.execute(
                    "SELECT value FROM meta WHERE key = 'schema_version'"
                ).fetchone()
            self.assertIsNotNone(row)
            self.assertEqual(str(row["value"]), SCHEMA_VERSION)

    def test_upsert_cluster_and_lookup_alias(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            cluster = {
                "id": 42,
                "case_name": "Example v. State",
                "citations": [{"volume": 1, "reporter": "Cal.", "page": "2"}],
            }
            library.upsert_cluster(cluster)

            result = library.read_lookup("1 Cal. 2")

            self.assertIsNotNone(result)
            assert result is not None
            self.assertEqual(result[0]["clusters"][0]["case_name"], "Example v. State")

    def test_upsert_cluster_rejects_case_without_official_reporter_citation(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()

            cluster_id = library.upsert_cluster(
                {
                    "id": 42,
                    "case_name": "Uncited Slip Opinion",
                    "citations": [{"volume": 99, "reporter": "P.3d", "page": 100}],
                }
            )

            self.assertEqual(cluster_id, "")
            self.assertEqual(library.list_case_entries(), [])

    def test_upsert_opinion_requires_matching_cited_parent(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            cited = {
                "id": 42,
                "case_name": "Cited Case",
                "citations": [{"volume": 1, "reporter": "Cal.", "page": 2}],
            }
            other = {
                "id": 43,
                "case_name": "Other Cited Case",
                "citations": [{"volume": 2, "reporter": "Cal.", "page": 3}],
            }
            library.upsert_cluster(cited)
            library.upsert_cluster(other)

            self.assertEqual(
                library.upsert_opinion(
                    {"id": 10, "cluster_id": 42, "plain_text": "Lead opinion."}
                ),
                "10",
            )
            self.assertEqual(
                library.upsert_opinion(
                    {"id": 11, "cluster_id": 99, "plain_text": "Uncited opinion."}
                ),
                "",
            )
            self.assertEqual(
                library.upsert_opinion(
                    {"id": 12, "cluster_id": 42, "plain_text": "Mismatched opinion."},
                    cluster=other,
                ),
                "",
            )
            library.update_case_opinion_ids("43", ["10"])

            self.assertIsNone(library.read_opinion("11"))
            self.assertIsNone(library.read_opinion("12"))
            self.assertEqual(library.read_case_opinion_ids("42"), ["10"])
            self.assertEqual(library.read_case_opinion_ids("43"), [])

    def test_library_case_index_uses_extracted_in_re_initial_title(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            library.upsert_cluster(
                {
                    "id": 5607709,
                    "case_name": "Vlasta Z. v. San Bernardino County Welfare Department",
                    "case_name_full": "In re B. G., Persons Coming Under the Juvenile Court Law.",
                    "case_name_short": "",
                    "citations": [{"volume": 1, "reporter": "Cal.App.5th", "page": 10}],
                }
            )

            self.assertEqual(library.list_case_entries()[0]["title"], "In re B.G.")

    def test_ensure_refreshes_legacy_case_titles(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            cluster = {
                "id": 42,
                "case_name": (
                    "In re Michael V.. Persons Coming Under the Juvenile Court Law. "
                    "Los Angeles County Department OF Children And Family Services"
                ),
            }
            with library.connection() as conn:
                conn.execute("DELETE FROM meta WHERE key = ?", ("case_titles_normalized_v4",))
                conn.execute(
                    """
                    INSERT OR REPLACE INTO cases(
                        cluster_id, title, citation_text, cluster_json, opinion_ids_json, added_at, last_accessed
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "42",
                        "In re Michael V.. Persons Coming Under the Juvenile Court Law.",
                        "",
                        json.dumps(cluster),
                        "[]",
                        "2026-01-01T00:00:00+00:00",
                        "2026-01-01T00:00:00+00:00",
                    ),
                )

            library.ensure()

            self.assertEqual(library.list_case_entries()[0]["title"], "In re Michael V.")

    def test_ensure_repairs_known_canonical_title_in_library(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            cluster = {
                "id": 1428347,
                "case_name": (
                    "People Ex Rel. Deparment of Corporations. v. "
                    "Speedee Oil Change Systems, Inc."
                ),
                "citations": [
                    {"volume": "20", "reporter": "Cal.4th", "page": "1135"}
                ],
            }
            now = "2026-01-01T00:00:00+00:00"
            with library.connection() as conn:
                conn.execute("DELETE FROM meta WHERE key = ?", ("case_titles_normalized_v4",))
                conn.execute(
                    """
                    INSERT INTO cases(
                        cluster_id, title, citation_text, cluster_json,
                        opinion_ids_json, added_at, last_accessed
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "1428347",
                        cluster["case_name"],
                        "20 Cal.4th 1135",
                        json.dumps(cluster),
                        "[]",
                        now,
                        now,
                    ),
                )

            library.ensure()

            self.assertEqual(
                library.list_case_entries()[0]["title"],
                "People v. SpeeDee Oil Change Systems, Inc.",
            )

    def test_ensure_repairs_estate_titles_in_library_and_research_sets(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            cluster = {
                "id": 5810948,
                "case_name": "Moss v. Moss",
                "case_name_full": (
                    "Estate of ROBERT CLINTON MOSS, SR., BARRY D. MOSS, "
                    "Contestant and v. LORRAINE BERGERON MOSS, as etc., and"
                ),
                "case_name_short": "Moss",
                "citations": [
                    {"volume": "204", "reporter": "Cal.App.4th", "page": "521"}
                ],
            }
            now = "2026-01-01T00:00:00+00:00"
            with library.connection() as conn:
                conn.execute("DELETE FROM meta WHERE key = ?", ("case_titles_normalized_v4",))
                conn.execute(
                    """
                    INSERT INTO cases(
                        cluster_id, title, citation_text, cluster_json,
                        opinion_ids_json, added_at, last_accessed
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "5810948",
                        "Moss v. Moss",
                        "204 Cal.App.4th 521",
                        json.dumps(cluster),
                        "[]",
                        now,
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO research_sets(
                        set_id, name, normalized_name, created_at, updated_at, last_accessed
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (1, "Example research", "example research", now, now, now),
                )
                conn.execute(
                    """
                    INSERT INTO research_set_items(
                        set_id, item_type, authority_id, title, citation, payload_json,
                        position, agent_selected, added_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        1,
                        "case",
                        "5810948",
                        "Moss v. Moss",
                        "204 Cal.App.4th 521",
                        json.dumps(cluster),
                        0,
                        0,
                        now,
                    ),
                )

            library.ensure()

            with library.connection() as conn:
                case_row = conn.execute(
                    "SELECT title, cluster_json FROM cases WHERE cluster_id = '5810948'"
                ).fetchone()
                item_row = conn.execute(
                    """
                    SELECT title, payload_json FROM research_set_items
                    WHERE set_id = 1 AND item_type = 'case' AND authority_id = '5810948'
                    """
                ).fetchone()
            self.assertIsNotNone(case_row)
            self.assertIsNotNone(item_row)
            assert case_row is not None
            assert item_row is not None
            self.assertEqual(case_row["title"], "Estate of Moss")
            self.assertEqual(item_row["title"], "Estate of Moss")
            self.assertEqual(json.loads(case_row["cluster_json"])["case_name"], "Moss v. Moss")
            self.assertEqual(json.loads(item_row["payload_json"])["case_name"], "Moss v. Moss")

    def test_ensure_v4_normalizes_initial_parties_in_derived_titles(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            cluster = {
                "id": "external-jh",
                "case_name": "JH v. GH",
                "case_name_short": "JH v. GH",
                "case_name_full": "JH v. GH",
                "citations": [
                    {"volume": "63", "reporter": "Cal.App.5th", "page": "633"}
                ],
            }
            now = "2026-01-01T00:00:00+00:00"
            with library.connection() as conn:
                conn.execute(
                    "DELETE FROM meta WHERE key = ?",
                    ("case_titles_normalized_v4",),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO meta(key, value) VALUES (?, ?)",
                    ("case_titles_normalized_v2", now),
                )
                conn.execute(
                    """
                    INSERT INTO cases(
                        cluster_id, title, citation_text, cluster_json,
                        opinion_ids_json, added_at, last_accessed
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "external-jh",
                        "JH v. GH",
                        "63 Cal.App.5th 633",
                        json.dumps(cluster),
                        "[]",
                        now,
                        now,
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO research_sets(
                        set_id, name, normalized_name, created_at, updated_at, last_accessed
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (1, "Initials research", "initials research", now, now, now),
                )
                conn.execute(
                    """
                    INSERT INTO research_set_items(
                        set_id, item_type, authority_id, title, citation, payload_json,
                        position, agent_selected, added_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        1,
                        "case",
                        "external-jh",
                        "JH v. GH",
                        "63 Cal.App.5th 633",
                        json.dumps(cluster),
                        0,
                        0,
                        now,
                    ),
                )

            library.ensure()

            with library.connection() as conn:
                case_row = conn.execute(
                    "SELECT title, cluster_json FROM cases WHERE cluster_id = 'external-jh'"
                ).fetchone()
                item_row = conn.execute(
                    """
                    SELECT title, payload_json FROM research_set_items
                    WHERE set_id = 1 AND item_type = 'case' AND authority_id = 'external-jh'
                    """
                ).fetchone()
                migration_row = conn.execute(
                    "SELECT value FROM meta WHERE key = 'case_titles_normalized_v4'"
                ).fetchone()
            self.assertIsNotNone(case_row)
            self.assertIsNotNone(item_row)
            self.assertIsNotNone(migration_row)
            assert case_row is not None
            assert item_row is not None
            self.assertEqual(case_row["title"], "J.H. v. G.H.")
            self.assertEqual(item_row["title"], "J.H. v. G.H.")
            self.assertEqual(json.loads(case_row["cluster_json"])["case_name"], "JH v. GH")
            self.assertEqual(json.loads(item_row["payload_json"])["case_name"], "JH v. GH")

    def test_ensure_repairs_reporter_only_imported_superior_court_writ_title(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            cluster = {
                "id": "external-110",
                "case_name": "110 Cal.App.5th 1132",
                "case_name_short": "110 Cal.App.5th 1132",
                "case_name_full": "110 Cal.App.5th 1132",
                "official_citation": "110 Cal.App.5th 1132",
                "citations": [{"volume": "110", "reporter": "Cal.App.5th", "page": "1132"}],
                "source_type": "user_imported_external_case",
            }
            opinion = {
                "id": "official-import-external-110",
                "cluster_id": "external-110",
                "plain_text": B_D_TEXT,
                "source_type": "user_imported_official_text",
            }
            library.upsert_cluster(cluster)
            library.upsert_opinion(opinion)
            library.update_case_opinion_ids("external-110", ["official-import-external-110"])
            library.upsert_lookup("110 Cal.App.5th 1132", [{"status": 200, "clusters": [cluster]}])
            with library.connection() as conn:
                conn.execute(
                    "DELETE FROM meta WHERE key = ?",
                    ("imported_case_names_normalized_v2",),
                )

            library.ensure()

            repaired = library.read_cluster("external-110")
            assert repaired is not None
            self.assertEqual(repaired["case_name"], "B.D. v. Superior Court")
            self.assertEqual(library.list_case_entries()[0]["title"], "B.D. v. Superior Court")
            lookup = library.read_lookup("110 Cal.App.5th 1132")
            assert lookup is not None
            self.assertEqual(lookup[0]["clusters"][0]["case_name"], "B.D. v. Superior Court")

    def test_json_cache_case_index_uses_extracted_in_re_initial_title(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            cache = JsonCache(Path(temp_dir))
            cache.ensure()
            cache.upsert_cluster(
                {
                    "id": 5608115,
                    "case_name": "Kings County Human Services Agency v. J.C.",
                    "case_name_full": "In re K.C., a Person Coming Under the Juvenile Court Law.",
                    "case_name_short": "J.C.",
                }
            )

            self.assertEqual(cache.list_case_entries()[0]["title"], "In re K.C.")

    def test_research_set_saves_whole_cache_and_load_replaces_cache(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library = CaseLibrary(root / "library.sqlite3")
            library.ensure()
            cache = JsonCache(root / "cache")
            cache.ensure()
            cache.upsert_cluster(
                {
                    "id": 42,
                    "case_name": "Example v. State",
                    "citations": [{"volume": 1, "reporter": "Cal.", "page": "2"}],
                }
            )
            cache.write_resource(
                "opinions",
                "10",
                {
                    "id": 10,
                    "cluster_id": 42,
                    "plain_text": "Example opinion text.",
                },
            )
            cache.update_case_opinions(
                {
                    "id": 42,
                    "case_name": "Example v. State",
                    "citations": [{"volume": 1, "reporter": "Cal.", "page": "2"}],
                },
                ["10"],
            )
            cache.set_agent_selected("42", True)
            cache.upsert_statute(
                {
                    "statute_id": "WIC:300",
                    "law_code": "WIC",
                    "section": "300",
                    "title": "Welfare and Institutions Code section 300",
                    "citation": "Welf. & Inst. Code, § 300",
                    "text": "300. A child comes within jurisdiction.",
                }
            )
            cache.upsert_rule(
                {
                    "rule_id": "CRC:8.11",
                    "rule_number": "8.11",
                    "title": "California Rules of Court, rule 8.11",
                    "citation": "Cal. Rules of Court, rule 8.11",
                    "text": "Rule 8.11. Scope.",
                }
            )
            cache.set_rule_agent_selected("CRC:8.11", True)
            cache.save_agent_answer(
                "This prior assessment should round-trip with the saved Research Set.",
                mode="appeal",
                title="Removal assessment",
            )
            answer_id = cache.list_agent_answer_entries()[0]["answer_id"]
            cache.set_agent_answer_selected(answer_id, True)

            saved = library.save_research_set("Example_research", cache)

            self.assertEqual(saved.name, "Example_research")
            metadata = cache.active_research_set_metadata()
            self.assertIsNotNone(metadata)
            assert metadata is not None
            self.assertEqual(metadata["active_research_set_id"], saved.set_id)
            self.assertEqual(metadata["active_research_set_name"], "Example_research")
            self.assertFalse(metadata["dirty"])
            self.assertEqual(saved.item_count, 4)
            self.assertEqual(saved.case_count, 1)
            self.assertEqual(saved.statute_count, 1)
            self.assertEqual(saved.rule_count, 1)
            self.assertEqual(saved.agent_answer_count, 1)
            self.assertIsNotNone(library.read_opinion("10"))

            cache.clear()
            cache.upsert_cluster({"id": 99, "case_name": "Other v. State"})
            cache.set_reader_position("case", "42", 1234)
            highlight = ReaderHighlight(0, 7, "Example")
            cache.set_reader_highlights("case", "42", [highlight])

            loaded = library.load_research_set_into_cache("Example_research", cache)

            self.assertEqual(loaded.set_id, saved.set_id)
            metadata = cache.active_research_set_metadata()
            self.assertIsNotNone(metadata)
            assert metadata is not None
            self.assertEqual(metadata["active_research_set_id"], saved.set_id)
            self.assertEqual(metadata["active_research_set_name"], "Example_research")
            self.assertFalse(metadata["dirty"])
            self.assertEqual([entry["cluster_id"] for entry in cache.list_case_entries()], ["42"])
            self.assertEqual([entry["statute_id"] for entry in cache.list_statute_entries()], ["WIC:300"])
            self.assertEqual([entry["rule_id"] for entry in cache.list_rule_entries()], ["CRC:8.11"])
            self.assertEqual([entry["answer_id"] for entry in cache.list_agent_answer_entries()], [answer_id])
            self.assertEqual(cache.read_agent_answer(answer_id)["title"], "Removal assessment")
            self.assertTrue(cache.is_agent_selected("42"))
            self.assertTrue(cache.is_rule_agent_selected("CRC:8.11"))
            self.assertTrue(cache.is_agent_answer_selected(answer_id))
            self.assertEqual(cache.reader_position("case", "42"), 1234)
            self.assertEqual(cache.reader_highlights("case", "42"), [highlight])

    def test_research_set_rename_preserves_snapshot_and_active_edits(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library = CaseLibrary(root / "library.sqlite3")
            library.ensure()
            cache = JsonCache(root / "cache")
            cache.upsert_cluster({"id": 42, "case_name": "Example v. State", "citations": [
                {"volume": 1, "reporter": "Cal.", "page": 2},
            ]})
            first = library.save_research_set("First", cache)
            active = library.save_research_set("Second", cache)
            cache.mark_active_research_set_dirty()
            original = cache.active_research_set_metadata()
            for proposed in ("  ", "  sECOND  "):
                with self.assertRaises(ValueError):
                    library.rename_research_set(first.set_id, proposed)
            self.assertEqual(library.read_research_set(first.set_id).name, "First")
            name = library.rename_research_set(first.set_id, "  New   name ")
            cache.rename_active_research_set(first.set_id, name)
            self.assertEqual(cache.active_research_set_metadata(), original)
            self.assertIsNone(library.read_research_set("First"))
            renamed = library.read_research_set("New name")
            self.assertEqual((renamed.set_id, renamed.items), (first.set_id, first.items))
            name = library.rename_research_set(active.set_id, "SECOND")
            cache.rename_active_research_set(active.set_id, name)
            metadata = cache.active_research_set_metadata()
            self.assertEqual(metadata["active_research_set_name"], "SECOND")
            self.assertTrue(metadata["dirty"])

    def test_research_set_duplicate_requires_replace(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library = CaseLibrary(root / "library.sqlite3")
            library.ensure()
            cache = JsonCache(root / "cache")
            cache.upsert_cluster(
                {
                    "id": 42,
                    "case_name": "Example v. State",
                    "citations": [{"volume": 1, "reporter": "Cal.", "page": 2}],
                }
            )

            first = library.save_research_set("Example_research", cache)
            with self.assertRaises(ValueError):
                library.save_research_set("Example_research", cache)

            cache.upsert_cluster(
                {
                    "id": 43,
                    "case_name": "Second v. State",
                    "citations": [{"volume": 2, "reporter": "Cal.", "page": 3}],
                }
            )
            with self.assertRaises(ValueError):
                library.save_research_set("Example_research", cache)
            self.assertIsNone(library.read_cluster("43"))
            self.assertTrue(cache.active_research_set_metadata()["dirty"])
            replaced = library.save_research_set("Example_research", cache, replace=True)

            self.assertEqual(replaced.set_id, first.set_id)
            self.assertEqual(replaced.case_count, 2)
            self.assertFalse(cache.active_research_set_metadata()["dirty"])

    def test_matching_research_set_for_cache_attaches_exact_leftover_cache(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library = CaseLibrary(root / "library.sqlite3")
            library.ensure()
            cache = JsonCache(root / "cache")
            cache.upsert_cluster(
                {
                    "id": 42,
                    "case_name": "Example v. State",
                    "citations": [{"volume": 1, "reporter": "Cal.", "page": 2}],
                }
            )

            saved = library.save_research_set("Example_research", cache)
            cache.clear_active_research_set()

            matched = library.matching_research_set_for_cache(cache)

            self.assertIsNotNone(matched)
            assert matched is not None
            self.assertEqual(matched.set_id, saved.set_id)
            metadata = cache.active_research_set_metadata()
            self.assertIsNotNone(metadata)
            assert metadata is not None
            self.assertEqual(metadata["active_research_set_id"], saved.set_id)
            self.assertFalse(metadata["dirty"])

    def test_matching_research_set_for_cache_ignores_partial_leftover_cache(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library = CaseLibrary(root / "library.sqlite3")
            library.ensure()
            cache = JsonCache(root / "cache")
            cache.upsert_cluster(
                {
                    "id": 42,
                    "case_name": "Example v. State",
                    "citations": [{"volume": 1, "reporter": "Cal.", "page": 2}],
                }
            )
            library.save_research_set("Example_research", cache)
            cache.clear_active_research_set()
            cache.upsert_cluster(
                {
                    "id": 43,
                    "case_name": "Second v. State",
                    "citations": [{"volume": 2, "reporter": "Cal.", "page": 3}],
                }
            )

            self.assertIsNone(library.matching_research_set_for_cache(cache))
            self.assertIsNone(cache.active_research_set_metadata())

    def test_research_set_rejects_uncited_cached_slip_opinion_payload(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library = CaseLibrary(root / "library.sqlite3")
            library.ensure()
            cache = JsonCache(root / "cache")
            cache.ensure()
            cache.upsert_cluster(
                {
                    "id": 42,
                    "case_name_short": "In re L.G.",
                    "precedential_status": "Published",
                    "date_filed": "2026-03-06",
                    "docket": {"docket_number": "A173218"},
                }
            )
            slip_payload = {
                "case_number": "A173218",
                "source_url": "https://www4.courts.ca.gov/opinions/archive/A173218.PDF",
                "date_filed": "2026-03-06",
                "display": {
                    "text": "[Slip opn. p. 1]\nSlip text.",
                    "source_field": "slip_pdf",
                    "page_markers": [
                        {
                            "page_label": "1",
                            "marker_text": "[Slip opn. p. 1]",
                            "start_offset": 0,
                            "end_offset": 16,
                            "source_field": "slip_pdf",
                        }
                    ],
                },
            }
            cache.write_slip_opinion_payload("A173218", slip_payload)

            with self.assertRaisesRegex(
                ValueError,
                "lack an official reporter citation.*In re L.G",
            ):
                library.save_research_set("Example_research", cache)

            self.assertEqual(library.list_research_sets(), [])
            self.assertEqual(library.list_case_entries(), [])
            self.assertEqual(cache.read_slip_opinion_payload("A173218"), slip_payload)

    def test_research_set_omits_temporary_slip_payload_for_cited_case(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library = CaseLibrary(root / "library.sqlite3")
            library.ensure()
            cache = JsonCache(root / "cache")
            cache.upsert_cluster(
                {
                    "id": 42,
                    "case_name": "Cited Case",
                    "citations": [{"volume": 1, "reporter": "Cal.", "page": 2}],
                    "docket": {"docket_number": "A173218"},
                }
            )
            slip_payload = {
                "case_number": "A173218",
                "display": {"text": "Temporary slip text.", "source_field": "slip_pdf"},
            }
            cache.write_slip_opinion_payload("A173218", slip_payload)

            saved = library.save_research_set("Example_research", cache)

            case_item = next(item for item in saved.items if item.item_type == "case")
            self.assertNotIn("_open_law_lens_slip_opinion", case_item.payload)
            self.assertEqual(cache.read_slip_opinion_payload("A173218"), slip_payload)

    def test_research_set_uncited_case_rejection_is_atomic(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library = CaseLibrary(root / "library.sqlite3")
            library.ensure()
            cache = JsonCache(root / "cache")
            cache.upsert_cluster(
                {
                    "id": 42,
                    "case_name": "Cited Case",
                    "citations": [{"volume": 1, "reporter": "Cal.", "page": 2}],
                }
            )
            saved = library.save_research_set("Example_research", cache)
            cache.upsert_cluster({"id": 43, "case_name": "Uncited Slip Opinion"})

            with self.assertRaisesRegex(ValueError, "Uncited Slip Opinion"):
                library.save_research_set("Example_research", cache, replace=True)

            unchanged = library.read_research_set(saved.set_id)
            assert unchanged is not None
            self.assertEqual(unchanged.case_count, 1)
            self.assertEqual(
                [item.authority_id for item in unchanged.items if item.item_type == "case"],
                ["42"],
            )
            self.assertIsNone(library.read_cluster("43"))

    def test_research_sets_survive_cache_clear_and_can_be_deleted(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            library = CaseLibrary(root / "library.sqlite3")
            library.ensure()
            cache = JsonCache(root / "cache")
            cache.upsert_cluster(
                {
                    "id": 42,
                    "case_name": "Example v. State",
                    "citations": [{"volume": 1, "reporter": "Cal.", "page": 2}],
                }
            )

            saved = library.save_research_set("Example_research", cache)
            cache.clear()

            self.assertEqual(library.list_research_sets()[0].set_id, saved.set_id)
            self.assertTrue(library.delete_research_set(saved.set_id))
            self.assertEqual(library.list_research_sets(), [])

    def test_library_case_index_uses_extracted_adoption_title(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            library.upsert_cluster(
                {
                    "id": 2607287,
                    "case_name": "Steven A. v. Rickie M.",
                    "case_name_full": (
                        "Adoption of KELSEY S., STEVEN A., Petitioner and Appellant, "
                        "v. RICKIE M., Objector and Respondent."
                    ),
                    "case_name_short": "Kelsey S.",
                    "citations": [{"volume": 1, "reporter": "Cal.4th", "page": 816}],
                }
            )

            self.assertEqual(library.list_case_entries()[0]["title"], "Adoption of Kelsey S.")

    def test_json_cache_case_index_uses_extracted_adoption_title(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            cache = JsonCache(Path(temp_dir))
            cache.ensure()
            cache.upsert_cluster(
                {
                    "id": 2607287,
                    "case_name": "Steven A. v. Rickie M.",
                    "case_name_full": (
                        "Adoption of KELSEY S., STEVEN A., Petitioner and Appellant, "
                        "v. RICKIE M., Objector and Respondent."
                    ),
                    "case_name_short": "Kelsey S.",
                }
            )

            self.assertEqual(cache.list_case_entries()[0]["title"], "Adoption of Kelsey S.")

    def test_library_case_index_normalizes_habeas_title(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            library.upsert_cluster(
                {
                    "id": 6239044,
                    "case_name": "In re Jesse Barber On Habeas Corpus",
                    "case_name_full": "IN RE Jesse BARBER on Habeas Corpus.",
                    "case_name_short": "",
                    "citations": [{"volume": 15, "reporter": "Cal.App.5th", "page": 368}],
                }
            )

            self.assertEqual(library.list_case_entries()[0]["title"], "In re Barber")

    def test_json_cache_case_index_normalizes_habeas_title(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            cache = JsonCache(Path(temp_dir))
            cache.ensure()
            cache.upsert_cluster(
                {
                    "id": 6239044,
                    "case_name": "In re Jesse Barber On Habeas Corpus",
                    "case_name_full": "IN RE Jesse BARBER on Habeas Corpus.",
                    "case_name_short": "",
                }
            )

            self.assertEqual(cache.list_case_entries()[0]["title"], "In re Barber")

    def test_json_cache_case_index_normalizes_stale_habeas_title(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            cache = JsonCache(Path(temp_dir))
            cache.ensure()
            cache.write_resource(
                "clusters",
                "6239044",
                {
                    "id": 6239044,
                    "case_name": "In re Jesse Barber On Habeas Corpus",
                    "case_name_full": "IN RE Jesse BARBER on Habeas Corpus.",
                    "case_name_short": "",
                },
            )
            cache.write_case_index(
                {
                    "6239044": {
                        "cluster_id": "6239044",
                        "title": "In re Jesse Barber on Habeas Corpus.",
                        "citation_text": "15 Cal. App. 5th 368",
                    }
                }
            )

            self.assertEqual(cache.list_case_entries()[0]["title"], "In re Barber")

    def test_json_cache_case_index_normalizes_stale_title_from_cluster_json(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            cache = JsonCache(Path(temp_dir))
            cache.ensure()
            cache.write_resource(
                "clusters",
                "2802799",
                {
                    "id": 2802799,
                    "case_name_full": "In Re D.P., a Person Coming Under the Juvenile Court Law.",
                    "case_name_short": "In re D.P. CA6",
                },
            )
            cache.write_case_index(
                {
                    "2802799": {
                        "cluster_id": "2802799",
                        "title": "In re D.P. CA6",
                        "citation_text": "237 Cal. App. 4th 911",
                    }
                }
            )

            self.assertEqual(cache.list_case_entries()[0]["title"], "In re D.P.")

    def test_upsert_lookup_canonicalizes_cluster_citations(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            lookup = [
                {
                    "status": 200,
                    "clusters": [
                        {
                            "id": 42,
                            "case_name": "Example v. State",
                            "citations": [
                                {"volume": 1, "reporter": "Cal.", "page": "2"},
                                {"volume": "99", "reporter": "P.3d", "page": "100"},
                            ],
                        }
                    ],
                }
            ]
            expected = [
                {
                    "status": 200,
                    "clusters": [
                        {
                            "id": 42,
                            "case_name": "Example v. State",
                            "official_citation": "1 Cal. 2",
                            "citations": [{"volume": "1", "reporter": "Cal.", "page": "2"}],
                        }
                    ],
                }
            ]

            library.upsert_lookup("1 Cal. 2", lookup)

            self.assertEqual(library.read_lookup("1   Cal. 2"), expected)
            self.assertIsNone(library.read_lookup("99 P.3d 100"))

    def test_upsert_lookup_filters_uncited_cluster_from_durable_library(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            cited = {
                "id": 42,
                "case_name": "Cited Case",
                "citations": [{"volume": 1, "reporter": "Cal.", "page": 2}],
            }
            uncited = {
                "id": 43,
                "case_name": "Uncited Slip Opinion",
                "citations": [],
            }

            library.upsert_lookup(
                "1 Cal. 2",
                [{"status": 200, "clusters": [cited, uncited]}],
            )

            result = library.read_lookup("1 Cal. 2")
            assert result is not None
            self.assertEqual(
                [cluster["id"] for cluster in result[0]["clusters"]],
                [42],
            )
            self.assertEqual(
                [entry["cluster_id"] for entry in library.list_case_entries()],
                ["42"],
            )

    def test_upsert_lookup_does_not_store_nonofficial_lookup_key(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            lookup = [
                {
                    "status": 200,
                    "clusters": [
                        {
                            "id": 42,
                            "case_name": "Example v. State",
                            "citations": [
                                {"volume": "1", "reporter": "Cal.", "page": "2"},
                                {"volume": "99", "reporter": "P.3d", "page": "100"},
                            ],
                        }
                    ],
                }
            ]

            library.upsert_lookup("99 P.3d 100", lookup)

            self.assertIsNone(library.read_lookup("99 P.3d 100"))
            self.assertIsNotNone(library.read_lookup("1 Cal. 2"))

    def test_ensure_normalizes_legacy_clusters_to_official_citation_only(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            polluted = {
                "id": 42,
                "case_name": "In re Caden C.",
                "official_citation": "11 Cal.5th 614",
                "citations": [
                    {"volume": "11", "reporter": "Cal.5th", "page": "614"},
                    {"volume": "34", "reporter": "Cal.App.5th", "page": "87"},
                ],
            }
            with library.connection() as conn:
                conn.execute("DELETE FROM meta WHERE key = ?", ("official_citation_only_normalized_v2",))
                conn.execute(
                    """
                    INSERT OR REPLACE INTO cases(
                        cluster_id, title, citation_text, cluster_json, opinion_ids_json, added_at, last_accessed
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "42",
                        "In re Caden C.",
                        "11 Cal.5th 614; 34 Cal.App.5th 87",
                        json.dumps(polluted),
                        "[]",
                        "2026-01-01T00:00:00+00:00",
                        "2026-01-01T00:00:00+00:00",
                    ),
                )
                conn.execute(
                    """
                    INSERT OR REPLACE INTO citation_aliases(normalized_citation, cluster_id, citation_text)
                    VALUES (?, ?, ?)
                    """,
                    ("34 cal.app.5th 87", "42", "34 Cal.App.5th 87"),
                )
                for lookup_key in ("34 cal.app.5th 87", "486 p.3d 1096"):
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO lookup_results(
                            normalized_citation, result_json, added_at, last_accessed
                        ) VALUES (?, ?, ?, ?)
                        """,
                        (
                            lookup_key,
                            json.dumps([{"status": 200, "clusters": [polluted]}]),
                            "2026-01-01T00:00:00+00:00",
                            "2026-01-01T00:00:00+00:00",
                        ),
                    )

            library.ensure()

            cluster = library.read_cluster("42")
            self.assertIsNotNone(cluster)
            assert cluster is not None
            self.assertEqual(cluster["official_citation"], "11 Cal.5th 614")
            self.assertEqual(cluster["citations"], [{"volume": "11", "reporter": "Cal.5th", "page": "614"}])
            self.assertIsNotNone(library.read_lookup("11 Cal.5th 614"))
            self.assertIsNone(library.read_lookup("34 Cal.App.5th 87"))
            self.assertIsNone(library.read_lookup("486 P.3d 1096"))

    def test_official_pagination_audit_identifies_ineligible_cases(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            eligible = {
                "id": 101,
                "case_name": "Eligible Case",
                "citations": [{"volume": "10", "reporter": "Cal.App.5th", "page": "25"}],
            }
            ineligible = {
                "id": 102,
                "case_name": "Ineligible Case",
                "citations": [{"volume": "11", "reporter": "Cal.App.5th", "page": "30"}],
            }
            library.upsert_cluster(eligible)
            library.upsert_opinion(
                {"id": 201, "cluster_id": 101, "plain_text": "[*25]Opening.\n\n[*26]Next."},
                cluster=eligible,
            )
            library.upsert_cluster(ineligible)
            library.upsert_opinion(
                {"id": 202, "cluster_id": 102, "plain_text": "No reporter page markers."},
                cluster=ineligible,
            )

            audit = library.official_pagination_audit()

            by_cluster = {candidate.cluster_id: candidate for candidate in audit}
            self.assertTrue(by_cluster["101"].eligible)
            self.assertFalse(by_cluster["102"].eligible)
            self.assertEqual(by_cluster["102"].marker_count, 0)
            self.assertIn("No embedded reporter page markers", by_cluster["102"].reason)

    def test_official_pagination_audit_keeps_combined_opinion_duplicates(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            cluster = {
                "id": 1176122,
                "case_name": "People v. Marsden",
                "citations": [{"volume": "2", "reporter": "Cal.3d", "page": "118"}],
            }
            library.upsert_cluster(cluster)
            library.upsert_opinion(
                {
                    "id": 9548598,
                    "cluster_id": 1176122,
                    "type": "040dissent",
                    "ordering_key": 2,
                    "plain_text": "McCOMB, J.\n\nI dissent.",
                },
                cluster=cluster,
            )
            library.upsert_opinion(
                {
                    "id": 1176122,
                    "cluster_id": 1176122,
                    "type": "010combined",
                    "plain_text": "[*118]Caption.\n\n[*120]Majority.\n\n[*134]Dissent.",
                },
                cluster=cluster,
            )
            library.upsert_opinion(
                {
                    "id": 9548597,
                    "cluster_id": 1176122,
                    "type": "020lead",
                    "ordering_key": 1,
                    "plain_text": "[*120]Majority.",
                },
                cluster=cluster,
            )

            result = library.prune_ineligible_official_pagination(create_backup=False)

            self.assertEqual(result.pruned, [])
            self.assertEqual(result.kept_count, 1)
            self.assertEqual(
                library.read_case_opinion_ids("1176122"),
                ["9548598", "1176122", "9548597"],
            )
            self.assertIsNotNone(library.read_opinion("9548598"))
            self.assertIsNotNone(library.read_opinion("1176122"))
            self.assertIsNotNone(library.read_opinion("9548597"))

    def test_prune_ineligible_official_pagination_removes_lookup_references(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            eligible = {
                "id": 101,
                "case_name": "Eligible Case",
                "citations": [{"volume": "10", "reporter": "Cal.App.5th", "page": "25"}],
            }
            ineligible = {
                "id": 102,
                "case_name": "Ineligible Case",
                "citations": [{"volume": "11", "reporter": "Cal.App.5th", "page": "30"}],
            }
            library.upsert_lookup("10 Cal.App.5th 25", [{"status": 200, "clusters": [eligible, ineligible]}])
            library.upsert_lookup("11 Cal.App.5th 30", [{"status": 200, "clusters": [ineligible]}])
            library.upsert_opinion(
                {"id": 201, "cluster_id": 101, "plain_text": "[*25]Opening.\n\n[*26]Next."},
                cluster=eligible,
            )
            library.upsert_opinion(
                {"id": 202, "cluster_id": 102, "plain_text": "No reporter page markers."},
                cluster=ineligible,
            )

            result = library.prune_ineligible_official_pagination(create_backup=False)

            self.assertIsNone(result.backup_path)
            self.assertEqual([candidate.cluster_id for candidate in result.pruned], ["102"])
            self.assertEqual(result.kept_count, 1)
            self.assertIsNotNone(library.read_cluster("101"))
            self.assertIsNotNone(library.read_opinion("201"))
            self.assertIsNone(library.read_cluster("102"))
            self.assertIsNone(library.read_opinion("202"))
            self.assertIsNone(library.read_lookup("11 Cal.App.5th 30"))
            mixed_lookup = library.read_lookup("10 Cal.App.5th 25")
            self.assertIsNotNone(mixed_lookup)
            assert mixed_lookup is not None
            self.assertEqual(
                [cluster["id"] for cluster in mixed_lookup[0]["clusters"]],
                [101],
            )

    def test_prune_ineligible_official_pagination_creates_backup(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            ineligible = {
                "id": 102,
                "case_name": "Ineligible Case",
                "citations": [{"volume": "11", "reporter": "Cal.App.5th", "page": "30"}],
            }
            library.upsert_cluster(ineligible)
            library.upsert_opinion(
                {"id": 202, "cluster_id": 102, "plain_text": "No reporter page markers."},
                cluster=ineligible,
            )

            result = library.prune_ineligible_official_pagination()

            self.assertIsNotNone(result.backup_path)
            assert result.backup_path is not None
            self.assertTrue(result.backup_path.exists())
            self.assertEqual(result.backup_path.parent, Path(temp_dir))

    def test_missing_citation_prune_removes_uncited_content_and_preserves_cited_case(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "library.sqlite3"
            library = CaseLibrary(db_path)
            library.ensure()
            cited = {
                "id": 101,
                "case_name": "Cited Without Pagination",
                "citations": [{"volume": 1, "reporter": "Cal.", "page": 2}],
            }
            uncited = {"id": 102, "case_name": "Uncited Slip Opinion", "citations": []}
            library.upsert_cluster(cited)
            now = "2026-01-01T00:00:00+00:00"
            with library.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO cases(
                        cluster_id, title, citation_text, cluster_json,
                        opinion_ids_json, added_at, last_accessed
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "102",
                        "Uncited Slip Opinion",
                        "",
                        json.dumps(uncited),
                        json.dumps(["202"]),
                        now,
                        now,
                    ),
                )
                for opinion_id, cluster_id in (("202", "102"), ("999", "missing")):
                    conn.execute(
                        """
                        INSERT INTO opinions(
                            opinion_id, cluster_id, opinion_json, display_text,
                            source_field, added_at, last_accessed
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            opinion_id,
                            cluster_id,
                            json.dumps({"id": opinion_id, "cluster_id": cluster_id}),
                            "Opinion text.",
                            "plain_text",
                            now,
                            now,
                        ),
                    )
                    conn.execute(
                        """
                        INSERT INTO page_markers(
                            opinion_id, marker_index, page_label, marker_text,
                            start_offset, end_offset, source_field
                        ) VALUES (?, 0, '1', '[*1]', 0, 4, 'plain_text')
                        """,
                        (opinion_id,),
                    )
                conn.execute(
                    """
                    INSERT INTO lookup_results(
                        normalized_citation, result_json, added_at, last_accessed
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (
                        "1 cal. 2",
                        json.dumps([{"status": 200, "clusters": [cited, uncited]}]),
                        now,
                        now,
                    ),
                )
                cited_with_slip = {
                    **cited,
                    "_open_law_lens_slip_opinion": {
                        "display": {"text": "Temporary slip text."}
                    },
                }
                for name, payload in (
                    ("Valid set", cited),
                    ("Invalid set", uncited),
                    ("Slip set", cited_with_slip),
                ):
                    cursor = conn.execute(
                        """
                        INSERT INTO research_sets(
                            name, normalized_name, created_at, updated_at, last_accessed
                        ) VALUES (?, ?, ?, ?, ?)
                        """,
                        (name, name.casefold(), now, now, now),
                    )
                    conn.execute(
                        """
                        INSERT INTO research_set_items(
                            set_id, item_type, authority_id, title, citation,
                            payload_json, position, agent_selected, added_at
                        ) VALUES (?, 'case', ?, ?, ?, ?, 0, 0, ?)
                        """,
                        (
                            int(cursor.lastrowid),
                            str(payload["id"]),
                            str(payload["case_name"]),
                            "1 Cal. 2" if payload is not uncited else "",
                            json.dumps(payload),
                            now,
                        ),
                    )
            raw_conn = sqlite3.connect(db_path)
            try:
                raw_conn.execute(
                    """
                    INSERT INTO page_markers(
                        opinion_id, marker_index, page_label, marker_text,
                        start_offset, end_offset, source_field
                    ) VALUES ('missing-opinion', 0, '1', '[*1]', 0, 4, 'plain_text')
                    """
                )
                raw_conn.commit()
            finally:
                raw_conn.close()

            audit = library.missing_official_citation_audit()

            self.assertEqual([candidate.cluster_id for candidate in audit.cases], ["102"])
            self.assertEqual(audit.retained_case_count, 1)
            self.assertEqual(audit.attached_opinion_count, 1)
            self.assertEqual(audit.orphan_opinion_count, 1)
            self.assertEqual(audit.orphan_marker_count, 1)
            self.assertEqual(audit.lookup_result_count, 1)
            self.assertEqual(
                [research_set.name for research_set in audit.invalid_research_sets],
                ["Invalid set", "Slip set"],
            )

            result = library.prune_missing_official_citations()

            self.assertIsNotNone(result.backup_path)
            assert result.backup_path is not None
            self.assertTrue(result.backup_path.exists())
            self.assertEqual([candidate.cluster_id for candidate in result.pruned], ["102"])
            self.assertEqual(result.kept_count, 1)
            self.assertEqual(result.removed_attached_opinion_count, 1)
            self.assertEqual(result.removed_orphan_opinion_count, 1)
            self.assertEqual(result.removed_orphan_marker_count, 1)
            self.assertEqual(result.rewritten_lookup_result_count, 1)
            self.assertIsNotNone(library.read_cluster("101"))
            self.assertIsNone(library.read_cluster("102"))
            self.assertIsNone(library.read_opinion("202"))
            self.assertIsNone(library.read_opinion("999"))
            self.assertEqual(
                [research_set.name for research_set in library.list_research_sets()],
                ["Valid set"],
            )
            lookup = library.read_lookup("1 Cal. 2")
            assert lookup is not None
            self.assertEqual(
                [cluster["id"] for cluster in lookup[0]["clusters"]],
                [101],
            )
            with library.connection() as conn:
                self.assertEqual(
                    int(conn.execute("SELECT COUNT(*) AS count FROM page_markers").fetchone()["count"]),
                    0,
                )

    def test_missing_citation_prune_backs_up_lookup_only_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "library.sqlite3"
            library = CaseLibrary(db_path)
            library.ensure()
            now = "2026-01-01T00:00:00+00:00"
            uncited = {"id": 102, "case_name": "Uncited Slip Opinion"}
            with library.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO lookup_results(
                        normalized_citation, result_json, added_at, last_accessed
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (
                        "uncited lookup",
                        json.dumps([{"status": 200, "clusters": [uncited]}]),
                        now,
                        now,
                    ),
                )

            audit = library.missing_official_citation_audit()
            self.assertEqual(audit.lookup_result_count, 1)

            result = library.prune_missing_official_citations()

            self.assertIsNotNone(result.backup_path)
            self.assertEqual(result.rewritten_lookup_result_count, 1)
            with library.connection() as conn:
                count = conn.execute(
                    "SELECT COUNT(*) AS count FROM lookup_results"
                ).fetchone()["count"]
            self.assertEqual(int(count), 0)

    def test_missing_citation_prune_backs_up_parent_and_reference_repairs(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            db_path = Path(temp_dir) / "library.sqlite3"
            library = CaseLibrary(db_path)
            library.ensure()
            first = {
                "id": 101,
                "case_name": "First Cited Case",
                "citations": [{"volume": 1, "reporter": "Cal.", "page": 2}],
            }
            second = {
                "id": 102,
                "case_name": "Second Cited Case",
                "citations": [{"volume": 2, "reporter": "Cal.", "page": 3}],
            }
            library.upsert_cluster(first)
            library.upsert_opinion(
                {"id": 202, "cluster_id": 102, "plain_text": "Second opinion."},
                cluster=second,
            )
            now = "2026-01-01T00:00:00+00:00"
            with library.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO opinions(
                        opinion_id, cluster_id, opinion_json, display_text,
                        source_field, added_at, last_accessed
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "201",
                        "missing-parent",
                        json.dumps({"id": 201, "plain_text": "First opinion."}),
                        "First opinion.",
                        "plain_text",
                        now,
                        now,
                    ),
                )
                conn.execute(
                    "UPDATE cases SET opinion_ids_json = ? WHERE cluster_id = ?",
                    (json.dumps(["201", "missing-opinion", "202"]), "101"),
                )

            audit = library.missing_official_citation_audit()

            self.assertEqual(audit.cases, [])
            self.assertEqual(audit.orphan_opinion_count, 0)
            self.assertEqual(audit.reparented_opinion_count, 1)
            self.assertEqual(audit.repaired_case_reference_count, 1)

            result = library.prune_missing_official_citations()

            self.assertIsNotNone(result.backup_path)
            self.assertEqual(result.reparented_opinion_count, 1)
            self.assertEqual(result.repaired_case_reference_count, 1)
            with library.connection() as conn:
                parent_id = conn.execute(
                    "SELECT cluster_id FROM opinions WHERE opinion_id = '201'"
                ).fetchone()["cluster_id"]
            self.assertEqual(str(parent_id), "101")
            self.assertEqual(library.read_case_opinion_ids("101"), ["201"])
            self.assertEqual(library.read_case_opinion_ids("102"), ["202"])

    def test_reader_evidence_survives_normalization_and_read_only_reopen(self) -> None:
        from open_law_lens.reader_footnotes import build_opinion_index, selection_pinpoint

        cluster = {'id': 42, 'case_name': 'In re Example',
                   'citations': [{'volume': 18, 'reporter': 'Cal.App.5th', 'page': 1044}]}
        raw = ('<p>É 😀 ( <b>test</b>) *1045 '
               '<a class="page-label" data-label="4">*4</a>'
               '<a class="page-label" data-label="1046">*1046</a> Result.'
               '<footnotemark>3</footnotemark></p><footnote label="3"><p>Note.</p></footnote>')
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'library.sqlite3'
            library = CaseLibrary(path)
            library.ensure()
            library.upsert_cluster(cluster)
            library.upsert_opinion({'id': 10, 'cluster_id': 42, 'html': raw}, cluster=cluster)
            with library.connection() as conn:
                conn.execute("UPDATE opinions SET display_text='stale'")
                conn.commit()
                before = tuple(conn.iterdump())
            reopened = CaseLibrary(path)
            display = reopened.read_opinion_display('10')
            self.assertEqual(display.text, 'É 😀 (test) [*1045] *4*1046 Result.[3]\n\n[3] Note.')
            self.assertEqual([(m.page_label, m.start_offset) for m in display.page_markers], [('1045', 11)])
            self.assertEqual([display.text[e.start:e.end] for e in display.reader_elements],
                             ['*4', '*1046', '[3]', '[3] Note.'])
            idx = build_opinion_index(display, 0, 1044, 'courtlistener')
            self.assertEqual(len(idx.links), 2)
            self.assertEqual(selection_pinpoint((idx,), display.text, display.text.index('Note'), len(display.text)),
                             '1046, fn. 3')
            with reopened.connection() as conn:
                self.assertEqual(tuple(conn.iterdump()), before)

    def test_courtlistener_footnote_labels_follow_source_not_position(self) -> None:
        source = (
            '<p>Order.<footnotemark>7</footnotemark> Next.</p>'
            '<footnote label="7">\n<p>First paragraph.</p><p>Continuation.</p></footnote>'
            '<footnote label="8"></footnote><footnote><p>Unnumbered.</p></footnote>'
            '<footnote label="10"><p><page-number label="1046">*1046</page-number> Last.</p></footnote>'
        )
        for field in ("html_with_citations", "xml_harvard"):
            with self.subTest(field=field):
                display = opinion_display_text({field: source})
                self.assertEqual(display.text, "Order.[7] Next.\n\n[7] First paragraph.\n\n"
                                 "Continuation.\n\nUnnumbered.\n\n[10] [*1046] Last.")
                marker, = display.page_markers
                self.assertEqual(display.text[marker.start_offset:marker.end_offset], "[*1046]")
                self.assertEqual([display.text[s.start_offset:s.end_offset].strip() for s in display.footnote_spans],
                                 ["[7] First paragraph.\n\nContinuation.", "Unnumbered.", "[10] [*1046] Last."])

    def test_opinion_display_text_preserves_explicit_page_markers(self) -> None:
        opinion = {
            "id": 10,
            "html_with_citations": (
                '<p id="b368-1">First <page-number label="373">*373</page-number>'
                "Second</p>"
            ),
        }

        display = opinion_display_text(opinion)

        self.assertEqual(display.text, "First [*373]Second")
        self.assertEqual(len(display.page_markers), 1)
        marker = display.page_markers[0]
        self.assertEqual(marker.page_label, "373")
        self.assertEqual(display.text[marker.start_offset:marker.end_offset], "[*373]")

    def test_opinion_display_text_styles_semantic_heading_without_page_marker(self) -> None:
        opinion = {
            "html_with_citations": (
                "<h2><page-number label='821'>*821</page-number>DISCUSSION</h2>"
                "<p>The court considered the statutory question presented on appeal.</p>"
            )
        }

        display = opinion_display_text(opinion)

        self.assertEqual(len(display.style_spans), 1)
        span = display.style_spans[0]
        self.assertEqual(span.kind, "heading")
        self.assertEqual(display.text[span.start_offset:span.end_offset], "DISCUSSION")

    def test_opinion_display_text_infers_conservative_plain_text_heading(self) -> None:
        opinion = {
            "plain_text": (
                "INTRODUCTION\n\n"
                "The court considered the statutory question presented on appeal."
            )
        }

        display = opinion_display_text(opinion)

        self.assertEqual(
            [display.text[span.start_offset:span.end_offset] for span in display.style_spans],
            ["INTRODUCTION"],
        )

    def test_opinion_display_text_styles_roman_prefixed_paragraph_heading(self) -> None:
        opinion = {
            "html_with_citations": (
                "<p>The court granted review.</p>"
                "<p>II. DISCUSSION</p>"
                "<p>The issue before us is one of standing, not appealability. "
                "(In re Aaron R. (2005) 130 Cal.App.4th 697, 702.)</p>"
            )
        }

        display = opinion_display_text(opinion)

        self.assertEqual(
            [display.text[span.start_offset:span.end_offset] for span in display.style_spans],
            ["II. DISCUSSION"],
        )

    def test_opinion_display_text_does_not_style_flattened_pre_text(self) -> None:
        opinion = {
            "html_with_citations": (
                "<pre>INTRODUCTION\n\n"
                "The court considered the statutory question presented on appeal.</pre>"
            )
        }

        display = opinion_display_text(opinion)

        self.assertEqual(display.style_spans, [])

    def test_opinion_display_text_keeps_pretty_printed_inline_citation_together(self) -> None:
        opinion = {
            "id": 10,
            "html_with_citations": (
                "<p>"
                "jurisdiction is supported by substantial evidence."
                "\n  <em>\n   (In re Alexis E.\n  </em>\n"
                '  (2009) <span class="citation">'
                '<a href="/opinion/2256739/in-re-alexis-e/#451">'
                "171 Cal.App.4th 438, 451</a></span>"
                " [90 Cal.Rptr.3d 44].)"
                "</p>"
            ),
        }

        display = opinion_display_text(opinion)

        self.assertEqual(
            display.text,
            (
                "jurisdiction is supported by substantial evidence. "
                "(In re Alexis E. (2009) 171 Cal.App.4th 438, 451 "
                "[90 Cal.Rptr.3d 44].)"
            ),
        )

    def test_opinion_display_text_keeps_pretty_printed_star_pagination_inline(self) -> None:
        opinion = {
            "id": 10,
            "html_with_citations": (
                "<p>serious emotional\n"
                '  <span citation-index="1" class="star-pagination" label="913"> \n'
                "   *913\n"
                "   </span>\n"
                "  damage.</p>"
            ),
        }

        display = opinion_display_text(opinion)

        self.assertEqual(display.text, "serious emotional [*913] damage.")
        self.assertEqual(len(display.page_markers), 1)
        marker = display.page_markers[0]
        self.assertEqual(marker.page_label, "913")
        self.assertEqual(display.text[marker.start_offset:marker.end_offset], "[*913]")

    def test_opinion_display_text_normalizes_page_word_star_pagination(self) -> None:
        opinion = {
            "id": 10,
            "html_with_citations": '<p>Text <span class="star-pagination">*Page 1566</span> continues.</p>',
        }

        display = opinion_display_text(opinion)

        self.assertEqual(display.text, "Text [*1566] continues.")
        self.assertEqual(len(display.page_markers), 1)
        marker = display.page_markers[0]
        self.assertEqual(marker.page_label, "1566")
        self.assertEqual(display.text[marker.start_offset:marker.end_offset], "[*1566]")

    def test_opinion_display_text_decodes_cp1252_em_dash_control(self) -> None:
        opinion = {"id": 10, "html_with_citations": "<p>Alpha \u0097 beta.</p>"}

        display = opinion_display_text(opinion)

        self.assertEqual(display.text, "Alpha \u2014 beta.")

    def test_plain_opinion_display_text_decodes_cp1252_em_dash_control(self) -> None:
        opinion = {"id": 10, "plain_text": "Alpha \u0097 beta."}

        display = opinion_display_text(opinion)

        self.assertEqual(display.text, "Alpha \u2014 beta.")

    def test_plain_opinion_display_text_collapses_malformed_quote_stacks(self) -> None:
        opinion = {"id": 10, "plain_text": 'Proof "`"disappears"\'" on appeal.'}

        display = opinion_display_text(opinion)

        self.assertEqual(display.text, 'Proof "`disappears\'" on appeal.')

    def test_html_opinion_display_text_collapses_malformed_quote_stacks(self) -> None:
        opinion = {"id": 10, "html_with_citations": '<p>Proof "`"disappears"\'" on appeal.</p>'}

        display = opinion_display_text(opinion)

        self.assertEqual(display.text, 'Proof "`disappears\'" on appeal.')

    def test_opinion_display_text_translates_markers_after_quote_stack_collapse(self) -> None:
        opinion = {
            "id": 10,
            "html_with_citations": (
                'Proof "`"disappears"\'" '
                '<page-number label="373">*373</page-number> after.'
            ),
        }

        display = opinion_display_text(opinion)

        self.assertEqual(display.text, 'Proof "`disappears\'" [*373] after.')
        self.assertEqual(display.text[display.page_markers[0].start_offset:display.page_markers[0].end_offset], "[*373]")

    def test_opinion_display_text_translates_markers_after_nested_wrapper_collapse(self) -> None:
        opinion = {
            "id": 10,
            "html_with_citations": (
                'The court said "\'must apply "substantial evidence".\'" '
                '<page-number label="997">*997</page-number> after.'
            ),
        }

        display = opinion_display_text(opinion)

        self.assertEqual(display.text, 'The court said "must apply `substantial evidence\'." [*997] after.')
        self.assertEqual(display.text[display.page_markers[0].start_offset:display.page_markers[0].end_offset], "[*997]")

    def test_plain_opinion_display_text_normalizes_raw_star_page_markers(self) -> None:
        opinion = {
            "id": 10,
            "plain_text": (
                "*513C.T. and D.A. appeal the juvenile court's order.\n\n"
                "The Agency filed a petition under *514Welfare and Institutions Code section 300.\n\n"
                "*323Once the Agency located D.R., it set a special hearing."
            ),
        }

        display = opinion_display_text(opinion)

        self.assertEqual(
            display.text,
            (
                "[*513]C.T. and D.A. appeal the juvenile court's order.\n\n"
                "The Agency filed a petition under [*514]Welfare and Institutions Code section 300.\n\n"
                "[*323]Once the Agency located D.R., it set a special hearing."
            ),
        )
        self.assertEqual(
            [marker.page_label for marker in display.page_markers],
            ["513", "514", "323"],
        )
        for marker in display.page_markers:
            self.assertEqual(display.text[marker.start_offset:marker.end_offset], marker.marker_text)

    def test_opinion_display_text_preserves_bracketed_star_page_markers(self) -> None:
        opinion = {"id": 10, "plain_text": "Alpha [*513] beta *514Gamma."}

        display = opinion_display_text(opinion)

        self.assertEqual(display.text, "Alpha [*513] beta [*514]Gamma.")
        self.assertEqual([marker.page_label for marker in display.page_markers], ["513", "514"])
        for marker in display.page_markers:
            self.assertEqual(display.text[marker.start_offset:marker.end_offset], marker.marker_text)

    def test_html_opinion_display_text_normalizes_untagged_raw_star_page_markers(self) -> None:
        opinion = {
            "id": 10,
            "html_with_citations": (
                "<p>*513C.T. and D.A. appeal the juvenile court's order.</p>"
                "<p>The Agency filed a petition under *514Welfare and Institutions Code section 300.</p>"
            ),
        }

        display = opinion_display_text(opinion)

        self.assertEqual(
            display.text,
            (
                "[*513]C.T. and D.A. appeal the juvenile court's order.\n\n"
                "The Agency filed a petition under [*514]Welfare and Institutions Code section 300."
            ),
        )
        self.assertEqual(
            [marker.page_label for marker in display.page_markers],
            ["513", "514"],
        )

    def test_opinion_display_text_preserves_reporter_header_lines(self) -> None:
        opinion = {
            "id": 10,
            "html_with_citations": (
                '<div><center><b><span class="citation">51 Cal.3d 368</span> '
                "(1990)</b></center>"
                '<center><b><span class="citation">795 P.2d 1244</span></b></center>'
                '<center><b><span class="citation">272 Cal. Rptr. 787</span></b></center>'
                "<center><h1>In re MALINDA S.<br>v.<br>RUSSELL S.</h1></center></div>"
            ),
        }

        display = opinion_display_text(opinion)

        self.assertEqual(
            display.text,
            (
                "51 Cal.3d 368 (1990)\n\n"
                "795 P.2d 1244\n\n"
                "272 Cal. Rptr. 787\n\n"
                "In re MALINDA S.\n\n"
                "v.\n\n"
                "RUSSELL S."
            ),
        )

    def test_opinion_display_text_does_not_infer_paragraph_page_ids(self) -> None:
        opinion = {
            "id": 10,
            "html_with_citations": '<p id="b368-1">First paragraph.</p><p id="b369-2">Second.</p>',
        }

        display = opinion_display_text(opinion)

        self.assertEqual(display.page_markers, [])
        self.assertNotIn("[*368]", display.text)

    def test_opinion_storage_keeps_page_marker_offsets(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            cluster = {
                "id": 42,
                "case_name": "Example v. State",
                "citations": [{"volume": 1, "reporter": "Cal.", "page": 2}],
            }
            opinion = {
                "id": 10,
                "cluster_id": 42,
                "html_with_citations": 'Alpha <page-number label="373">*373</page-number> beta.',
            }

            library.upsert_cluster(cluster)
            library.upsert_opinion(opinion, cluster=cluster)
            display = library.read_opinion_display("10")

            self.assertIsNotNone(display)
            assert display is not None
            self.assertEqual(display.text, "Alpha [*373] beta.")
            self.assertEqual(display.text[display.page_markers[0].start_offset:display.page_markers[0].end_offset], "[*373]")

    def test_read_opinion_display_collapses_stored_quote_stacks_and_translates_offsets(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            stored_text = 'Proof "`"disappears"\'" [*373] after.'
            marker_start = stored_text.index("[*373]")
            with library.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO opinions(
                        opinion_id, cluster_id, opinion_json, display_text, source_field, added_at, last_accessed
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "10",
                        "42",
                        "null",
                        stored_text,
                        "plain_text",
                        "2026-01-01T00:00:00+00:00",
                        "2026-01-01T00:00:00+00:00",
                    ),
                )
                conn.execute(
                    """
                    INSERT INTO page_markers(
                        opinion_id, marker_index, page_label, marker_text, start_offset, end_offset, source_field
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    ("10", 0, "373", "[*373]", marker_start, marker_start + len("[*373]"), "plain_text"),
                )

            display = library.read_opinion_display("10")

            self.assertIsNotNone(display)
            assert display is not None
            self.assertEqual(display.text, 'Proof "`disappears\'" [*373] after.')
            self.assertEqual(display.text[display.page_markers[0].start_offset:display.page_markers[0].end_offset], "[*373]")

    def test_read_opinion_display_regenerates_from_stored_opinion_json(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
            library.ensure()
            opinion = {
                "id": 10,
                "cluster_id": 42,
                "html_with_citations": (
                    '<p>Alpha <span class="star-pagination" label="913"> *913 </span> beta.</p>'
                ),
            }
            with library.connection() as conn:
                conn.execute(
                    """
                    INSERT INTO opinions(
                        opinion_id, cluster_id, opinion_json, display_text, source_field, added_at, last_accessed
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "10",
                        "42",
                        json.dumps(opinion),
                        "stale display text",
                        "html_with_citations",
                        "2026-01-01T00:00:00+00:00",
                        "2026-01-01T00:00:00+00:00",
                    ),
                )

            display = library.read_opinion_display("10")

            self.assertIsNotNone(display)
            assert display is not None
            self.assertEqual(display.text, "Alpha [*913] beta.")
            self.assertEqual(display.text[display.page_markers[0].start_offset:display.page_markers[0].end_offset], "[*913]")


def _sh_opinion_text(markers=(170, 171, 172)) -> str:
    """Public S.H.-style fixture: title, year, and reporter markers."""
    paragraphs = [
        "82 Cal.App.5th 166 (2022)",
        "In re S.H., a Person Coming Under the Juvenile Court Law.",
    ]
    for page in markers:
        paragraphs.append(f"[*{page}] Reasoning on page {page} continues here.")
    return "\n\n".join(paragraphs)


class DurableCaseMatchTests(unittest.TestCase):
    """Conservative cross-cluster durable-case reconciliation.

    A CourtListener cluster stored under one identity (for example the uncited
    search cluster 7856391) must reconcile to the durable, officially
    paginated In re S.H. copy under its imported ``external-`` identity only
    on exact citation or exact title/year evidence — and never mutate the
    library while doing it.
    """

    DURABLE_ID = "external-863c24eb9e52f74a"
    SH_SOURCE_URL = "https://scholar.google.com/scholar_case?case=863c24eb9e52f74a"

    @staticmethod
    def _library(temp_dir: str) -> CaseLibrary:
        library = CaseLibrary(Path(temp_dir) / "library.sqlite3")
        library.ensure()
        return library

    @staticmethod
    def _durable_cluster(
        *,
        cluster_id: str = "external-863c24eb9e52f74a",
        case_name: str = "In re S.H.",
        date_filed: str = "2022",
        citation: str = "82 Cal.App.5th 166",
        source_url: str = "",
    ) -> dict[str, object]:
        return {
            "id": cluster_id,
            "case_name": case_name,
            "case_name_short": case_name,
            "case_name_full": case_name,
            "date_filed": date_filed,
            "official_citation": citation,
            "citations": [{"volume": "82", "reporter": "Cal.App.5th", "page": "166"}],
            "source_url": source_url,
        }

    @staticmethod
    def _incoming_sh_cluster(**overrides: object) -> dict[str, object]:
        cluster: dict[str, object] = {
            "id": 7856391,
            "case_name": "In re S.H., a Person Coming Under the Juvenile Court Law.",
            "date_filed": "2022-05-31",
            "citations": [],
        }
        cluster.update(overrides)
        return cluster

    def _store_sh_case(
        self,
        library: CaseLibrary,
        *,
        cluster: dict[str, object] | None = None,
        opinion_text: str | None = None,
        opinion_id: str = "official-import-external-sh-1",
    ) -> None:
        durable = cluster if cluster is not None else self._durable_cluster()
        library.upsert_cluster(dict(durable))  # type: ignore[arg-type]
        library.upsert_opinion(
            {
                "id": opinion_id,
                "cluster_id": str(durable["id"]),  # type: ignore[arg-type]
                "plain_text": (
                    opinion_text
                    if opinion_text is not None
                    else _sh_opinion_text()
                ),
                "source_url": str(
                    durable.get("source_url") or ""
                ),
            },
            cluster=dict(durable),  # type: ignore[arg-type]
        )

    def test_uncited_cluster_matches_by_exact_title_and_year(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = self._library(temp_dir)
            self._store_sh_case(library)

            match = library.find_official_durable_match(
                self._incoming_sh_cluster()
            )

            self.assertIsNotNone(match)
            assert match is not None
            self.assertEqual(match.cluster_id, self.DURABLE_ID)
            self.assertEqual(match.title, "In re S.H.")
            self.assertEqual(match.official_citation, "82 Cal.App.5th 166")
            self.assertIn("In re S.H.", match.text)
            self.assertEqual(match.marker_count, 3)

    def test_exact_official_citation_takes_priority(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = self._library(temp_dir)
            self._store_sh_case(library)
            cited = self._incoming_sh_cluster(
                case_name="A Completely Different Caption",
                citations=[{"volume": "82", "reporter": "Cal.App.5th", "page": "166"}],
            )

            match = library.find_official_durable_match(cited)

            self.assertIsNotNone(match)
            assert match is not None
            self.assertEqual(match.cluster_id, self.DURABLE_ID)

    def test_wrong_year_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = self._library(temp_dir)
            self._store_sh_case(library)

            self.assertIsNone(
                library.find_official_durable_match(
                    self._incoming_sh_cluster(date_filed="2021-05-31")
                )
            )

    def test_missing_incoming_year_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = self._library(temp_dir)
            self._store_sh_case(library)

            self.assertIsNone(
                library.find_official_durable_match(
                    self._incoming_sh_cluster(date_filed="")
                )
            )

    def test_missing_stored_year_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = self._library(temp_dir)
            self._store_sh_case(
                library,
                cluster=self._durable_cluster(date_filed=""),
            )

            self.assertIsNone(
                library.find_official_durable_match(self._incoming_sh_cluster())
            )

    def test_conflicting_years_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = self._library(temp_dir)
            self._store_sh_case(
                library,
                cluster=self._durable_cluster(date_filed="2019"),
            )

            self.assertIsNone(
                library.find_official_durable_match(self._incoming_sh_cluster())
            )

    def test_title_mismatch_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = self._library(temp_dir)
            self._store_sh_case(library)

            self.assertIsNone(
                library.find_official_durable_match(
                    self._incoming_sh_cluster(case_name="In re S.G.")
                )
            )

    def test_ineligible_marker_count_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = self._library(temp_dir)
            self._store_sh_case(
                library,
                opinion_text=(
                    "82 Cal.App.5th 166 (2022)\n\n"
                    "In re S.H., a Person Coming Under the Juvenile Court Law.\n\n"
                    "Reasoning without any embedded reporter markers."
                ),
            )

            self.assertIsNone(
                library.find_official_durable_match(self._incoming_sh_cluster())
            )

    def test_duplicate_eligible_candidates_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = self._library(temp_dir)
            self._store_sh_case(library)
            self._store_sh_case(
                library,
                cluster=self._durable_cluster(cluster_id="external-9999aaaabbbbcccc"),
                opinion_text=_sh_opinion_text(markers=(170, 171, 173)),
                opinion_id="official-import-external-sh-2",
            )

            self.assertIsNone(
                library.find_official_durable_match(self._incoming_sh_cluster())
            )

    def test_opinion_source_url_wins_over_cluster_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = self._library(temp_dir)
            # Imported Scholar opinion attached to a CourtListener-style
            # cluster that itself carries no stored source_url.
            self._store_sh_case(
                library,
                cluster=self._durable_cluster(
                    cluster_id="7856391",
                    source_url="",
                ),
            )
            with library.connection() as conn:
                opinion_row = conn.execute(
                    "SELECT opinion_id FROM opinions WHERE cluster_id = ?",
                    ("7856391",),
                ).fetchone()
                assert opinion_row is not None
                opinion = json.loads(
                    str(
                        conn.execute(
                            "SELECT opinion_json FROM opinions WHERE opinion_id = ?",
                            (str(opinion_row["opinion_id"]),),
                        ).fetchone()["opinion_json"]
                    )
                )
                opinion["source_url"] = self.SH_SOURCE_URL
                conn.execute(
                    "UPDATE opinions SET opinion_json = ? WHERE opinion_id = ?",
                    (
                        json.dumps(opinion),
                        str(opinion_row["opinion_id"]),
                    ),
                )

            match = library.find_official_durable_match(self._incoming_sh_cluster())

            self.assertIsNotNone(match)
            assert match is not None
            self.assertEqual(match.source_url, self.SH_SOURCE_URL)

    def test_reconciliation_is_completely_read_only(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = self._library(temp_dir)
            self._store_sh_case(
                library,
                cluster=self._durable_cluster(
                    source_url=self.SH_SOURCE_URL,
                ),
            )

            def _snapshot() -> dict[str, object]:
                with library.connection() as conn:
                    cases = conn.execute(
                        "SELECT cluster_id, last_accessed, opinion_ids_json FROM cases"
                    ).fetchall()
                    opinions = conn.execute(
                        "SELECT opinion_id, last_accessed FROM opinions"
                    ).fetchall()
                    meta = conn.execute("SELECT key, value FROM meta ORDER BY key").fetchall()
                return {
                    "cases": [(str(r["cluster_id"]), str(r["last_accessed"]), str(r["opinion_ids_json"])) for r in cases],
                    "opinions": [(str(r["opinion_id"]), str(r["last_accessed"])) for r in opinions],
                    "meta": [(str(r["key"]), str(r["value"])) for r in meta],
                }

            before = _snapshot()
            for _ in range(2):
                match = library.find_official_durable_match(self._incoming_sh_cluster())
                self.assertIsNotNone(match)
            after = _snapshot()

            self.assertEqual(before, after)
            # Schema version and every one-time migration marker untouched.
            self.assertIn(("schema_version", SCHEMA_VERSION), after["meta"])

    def test_missing_years_never_title_match(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = self._library(temp_dir)
            self._store_sh_case(library, cluster=self._durable_cluster(date_filed=""))
            self.assertIsNone(
                library.find_official_durable_match(self._incoming_sh_cluster())
            )

    def test_citation_alias_requires_exact_parts(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            library = self._library(temp_dir)
            self._store_sh_case(library)

            self.assertIsNone(
                library.find_official_durable_match(
                    self._incoming_sh_cluster(
                        citations=[{"volume": "83", "reporter": "Cal.App.5th", "page": "166"}]
                    )
                )
            )


if __name__ == "__main__":
    unittest.main()
