import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from client import cli
from client.api import PulseRelayClient, PulseRelayError


@pytest.fixture()
def api(client):
    # `client` fixture starts the app; reuse its TestClient as the HTTP transport.
    return PulseRelayClient(base_url="http://testserver", api_key="test-secret", http=client)


def test_client_roundtrip(api):
    post = api.schedule("via client", ["mock"], "2030-01-01T10:00:00Z", ["a", "b"])
    assert api.get_post(post["id"])["tags"] == ["a", "b"]
    assert api.edit_post(post["id"], content="edited")["content"] == "edited"
    assert api.trigger(post["id"])["status"] == "published"
    assert api.stats()["counts"]["published"] == 1
    assert api.health()["status"] == "ok"


def test_client_errors_are_readable(api):
    with pytest.raises(PulseRelayError, match="404"):
        api.get_post(404)
    with pytest.raises(PulseRelayError, match="x:"):
        api.schedule("a" * 300, ["x"], "2030-01-01T10:00:00Z")
    bad = PulseRelayClient(base_url="http://testserver", api_key="nope", http=api._http)
    with pytest.raises(PulseRelayError, match="401"):
        bad.list_posts()


def test_cli_end_to_end(api, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "get_client", lambda: api)
    runner = CliRunner()

    result = runner.invoke(cli.app, ["schedule", "Hello [brackets] CLI", "-p", "mock", "-t", "oss,python", "-m", "0"])
    assert result.exit_code == 0 and "Scheduled Post #1" in result.output

    assert "Hello" in runner.invoke(cli.app, ["list"]).output
    shown = runner.invoke(cli.app, ["show", "1"])
    assert shown.exit_code == 0 and "[brackets]" in shown.output  # not eaten by rich markup

    assert runner.invoke(cli.app, ["edit", "1", "--content", "new text"]).exit_code == 0
    assert "published" in runner.invoke(cli.app, ["trigger", "1"]).output

    # server-side errors become a clean message + exit code 1, not a traceback
    again = runner.invoke(cli.app, ["trigger", "1"])
    assert again.exit_code == 1 and "already published" in again.output

    assert runner.invoke(cli.app, ["platforms"]).exit_code == 0
    assert runner.invoke(cli.app, ["stats"]).exit_code == 0


def test_cli_csv_import(api, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "get_client", lambda: api)
    csv_file = tmp_path / "posts.csv"
    csv_file.write_text(
        "content,platforms,scheduled_at,tags,recurrence\n"
        'First post,mock,2030-01-01T09:00,"a;b",none\n'
        f'{"x" * 400},x,2030-01-01T09:00,,none\n'
    )
    result = CliRunner().invoke(cli.app, ["import", str(csv_file)])
    assert result.exit_code == 1  # one row skipped
    assert "1 scheduled, 1 skipped" in result.output


def test_cli_rejects_conflicting_time_options(api, monkeypatch):
    monkeypatch.setattr(cli, "get_client", lambda: api)
    result = CliRunner().invoke(cli.app, ["schedule", "x", "--at", "2030-01-01T10:00", "-m", "5"])
    assert result.exit_code != 0
