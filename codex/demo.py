"""A disposable, read-only approval exercise for a local Codex chat."""

from pathlib import Path
from tempfile import TemporaryDirectory

from codex.form import FormServer, Scope, serve
from codex.form_probe import AGENT, SESSION, TURN, seal


class DemoServer(FormServer):
    def __init__(self, directory: Path):
        super().__init__(directory / "fixture.db", Scope(SESSION, AGENT, TURN))
        self.fixture_id = seal(directory, self.database)

    def start_form(self, call_id, approval_id):
        if approval_id != "demo":
            return [self.finish(call_id, "request_unavailable")]
        return super().start_form(call_id, self.fixture_id)


if __name__ == "__main__":
    with TemporaryDirectory(prefix="gaia-preview-") as tmp:
        serve(DemoServer(Path(tmp)))
