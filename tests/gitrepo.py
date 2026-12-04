"""A throwaway git repository for tests."""
import os
import subprocess

_IDENT = ["-c", "user.name=test", "-c", "user.email=test@example.com"]


class Repo:
    def __init__(self, path: str):
        self.path = str(path)
        os.makedirs(self.path, exist_ok=True)
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> str:
        done = subprocess.run(
            ["git", "-C", self.path, *_IDENT, *args],
            capture_output=True, check=True,
        )
        return done.stdout.decode("utf-8", errors="replace").strip()

    def write(self, rel: str, text: str) -> str:
        full = os.path.join(self.path, *rel.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as handle:
            handle.write(text)
        return full

    def commit(self, files: dict[str, str], message: str) -> str:
        """Write ``files`` (relative path -> text), commit them, return the sha."""
        for rel, text in files.items():
            self.write(rel, text)
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.head()

    def head(self) -> str:
        return self.git("rev-parse", "HEAD")

    def abs(self, rel: str) -> str:
        return os.path.join(self.path, *rel.split("/"))
