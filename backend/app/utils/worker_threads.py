"""How many of the server's request threads one kind of caller may hold."""
import os

DEFAULT_THREADS = 100


def share_of_threads(percent, at_least=4):
    """*percent* of the worker's threads. The systemd unit and the Docker image
    both start gunicorn with SERVERKIT_THREADS."""
    try:
        threads = int(os.environ.get('SERVERKIT_THREADS') or DEFAULT_THREADS)
    except ValueError:
        threads = DEFAULT_THREADS
    return max(at_least, threads * percent // 100)
