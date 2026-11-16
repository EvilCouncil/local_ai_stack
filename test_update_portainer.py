import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

import update_portainer


class TestLoadDotenv:
    def test_parses_quotes_comments_and_export(self, tmp_path: Path):
        env_file = tmp_path / ".env"
        env_file.write_text(
            "# comment\n"
            "OPENCODE_SERVER_PASSWORD='secret1'\n"
            'export OPENCHAMBER_UI_PASSWORD="secret2"\n'
            "EMPTY=\n"
        )
        parsed = update_portainer.load_dotenv(env_file)
        assert parsed == {
            "OPENCODE_SERVER_PASSWORD": "secret1",
            "OPENCHAMBER_UI_PASSWORD": "secret2",
            "EMPTY": "",
        }


class TestResolveEndpoint:
    ENDPOINTS = [
        {"Id": 3, "Name": "control.evilcouncil.org", "Status": 1},
        {"Id": 7, "Name": "cortana.evilcouncil.org", "Status": 1},
    ]

    def test_resolves_short_hostname(self):
        ep = update_portainer.resolve_endpoint(self.ENDPOINTS, "cortana")
        assert ep["Id"] == 7

    def test_resolves_numeric_id(self):
        ep = update_portainer.resolve_endpoint(self.ENDPOINTS, "7")
        assert ep["Name"] == "cortana.evilcouncil.org"

    def test_raises_on_unknown(self):
        with pytest.raises(update_portainer.PortainerError):
            update_portainer.resolve_endpoint(self.ENDPOINTS, "missing")


class TestMergeAndRedact:
    def test_preserves_existing_env_and_applies_overrides(self):
        existing = [
            {"name": "OPENCODE_SERVER_PASSWORD", "value": "old"},
            {"name": "API_SERVER_KEY", "value": "keep-me"},
        ]
        merged = update_portainer.merge_stack_env(
            existing, {"OPENCODE_SERVER_PASSWORD": "new", "HF_TOKEN": ""}
        )
        as_dict = {item["name"]: item["value"] for item in merged}
        assert as_dict == {
            "OPENCODE_SERVER_PASSWORD": "new",
            "API_SERVER_KEY": "keep-me",
        }

    def test_redact_masks_secrets_only(self):
        payload = {
            "env": [
                {"name": "OPENCODE_SERVER_USERNAME", "value": "opencode"},
                {"name": "OPENCODE_SERVER_PASSWORD", "value": "supersecret"},
            ]
        }
        redacted = update_portainer.redact_payload(payload)
        assert redacted["env"][0]["value"] == "opencode"
        assert redacted["env"][1]["value"] == "<redacted:11 chars>"


class TestMainFlows:
    def _mock_client(self, stacks: list[dict], endpoint_status: int = 1) -> MagicMock:
        client = MagicMock()
        client.list_endpoints.return_value = [
            {"Id": 7, "Name": "cortana.evilcouncil.org", "Status": endpoint_status}
        ]
        client.list_stacks.return_value = stacks
        client.list_stack_containers.return_value = []
        client.list_conflicting_containers.return_value = []
        return client

    def test_create_stack_and_stop_legacy(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
        env_file = tmp_path / ".env"
        env_file.write_text(
            "PORTAINER_TOKEN=ptr_test\n"
            "OPENCODE_SERVER_PASSWORD=pw1\n"
            "OPENCHAMBER_UI_PASSWORD=pw2\n"
            "API_SERVER_KEY=key12345\n"
            "HERMES_DASHBOARD_BASIC_AUTH_PASSWORD=pw345678\n"
        )
        for k in update_portainer.REQUIRED_STACK_VARS:
            monkeypatch.delenv(k, raising=False)
        monkeypatch.delenv("PORTAINER_TOKEN", raising=False)

        mock_client = self._mock_client(
            stacks=[{"Id": 34, "Name": "opencode", "EndpointId": 7, "Status": 1}]
        )
        mock_client.create_git_stack.return_value = {"Id": 42}

        with patch("update_portainer.PortainerClient", return_value=mock_client):
            rc = update_portainer.main(["deploy", "--env-file", str(env_file), "--stop-legacy"])

        assert rc == 0
        mock_client.stop_stack.assert_called_once_with(34, 7)
        mock_client.create_git_stack.assert_called_once()
        eid, payload = mock_client.create_git_stack.call_args[0]
        assert eid == 7
        assert payload["name"] == "local-ai-stack"
        assert payload["autoUpdate"]["forcePullImage"] is True

    def test_redeploy_existing_preserves_portainer_secrets(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ):
        env_file = tmp_path / ".env"
        env_file.write_text("PORTAINER_TOKEN=ptr_test\n")
        for k in update_portainer.REQUIRED_STACK_VARS:
            monkeypatch.delenv(k, raising=False)

        existing_env = [{"name": k, "value": f"val-{k}"} for k in update_portainer.REQUIRED_STACK_VARS]
        mock_client = self._mock_client(
            stacks=[{"Id": 42, "Name": "local-ai-stack", "EndpointId": 7, "Status": 1}]
        )
        mock_client.get_stack.return_value = {"Id": 42, "Env": existing_env}
        mock_client.redeploy_git_stack.return_value = {"Id": 42, "UpdateDate": 1700000000}

        with patch("update_portainer.PortainerClient", return_value=mock_client):
            rc = update_portainer.main(["deploy", "--env-file", str(env_file)])

        assert rc == 0
        mock_client.redeploy_git_stack.assert_called_once()
        stack_id, eid, payload = mock_client.redeploy_git_stack.call_args[0]
        assert (stack_id, eid) == (42, 7)
        assert payload["pullImage"] is True
        assert len(payload["env"]) == 4

    def test_refuses_deploy_when_endpoint_offline(self, tmp_path: Path):
        env_file = tmp_path / ".env"
        env_file.write_text("PORTAINER_TOKEN=ptr_test\n")
        mock_client = self._mock_client(stacks=[], endpoint_status=2)

        with patch("update_portainer.PortainerClient", return_value=mock_client):
            rc = update_portainer.main(["deploy", "--env-file", str(env_file)])

        assert rc == 1
        mock_client.create_git_stack.assert_not_called()
