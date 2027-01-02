"""Private reader pipe endpoint, launched only by reader_processes."""
import sys
from multiprocessing.connection import Connection

from .reader_jobs import Annotation, Extraction


def serve(channel: Connection) -> None:
    with channel:
        try:
            channel.send('ready')
            while True:
                serial, job = channel.recv()
                if not isinstance(job, (Extraction, Annotation)):
                    return
                try:
                    result = job.run()
                except Exception:
                    result = None  # Never send source-bearing exceptions.
                channel.send((serial, result))
                del job, result
        except (EOFError, OSError):
            return


if __name__ == '__main__':
    serve(Connection(int(sys.argv[1])))
