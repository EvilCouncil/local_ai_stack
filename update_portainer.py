#!/usr/bin/env python3
"""Create, update (GitOps redeploy), or inspect the `local-ai-stack` in Portainer CE.

Zero third-party dependencies (Python 3 stdlib only).

Usage examples:
  # Check endpoint & stack status on cortana
  PORTAINER_TOKEN=ptr_... ./update_portainer.py status

  # Preview create/redeploy payload without mutating Portainer
  PORTAINER_TOKEN=ptr_... ./update_portainer.py deploy --dry-run

  # First-time deploy (reads stack secrets from .env or environment; optionally stops legacy opencode stack)
  PORTAINER_TOKEN=ptr_... ./update_portainer.py deploy --stop-legacy

  # Trigger immediate Git pull + GHCR image redeploy on an existing stack
  PORTAINER_TOKEN=ptr_... ./update_portainer.py
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request

REPO_ROOT = Path(__file__).resolve().parent
DEFAULT_PORTAINER_URL = "https://portainer.evilcouncil.org"
DEFAULT_ENDPOINT = "cortana"
DEFAULT_ENDPOINT_FALLBACK_ID = 7
DEFAULT_STACK_NAME = "local-ai-stack"
DEFAULT_REPO_URL = "https://github.com/EvilCouncil/local_ai_stack"
DEFAULT_GIT_REF = "refs/heads/main"
DEFAULT_COMPOSE_FILE = "docker-compose.yml"
DEFAULT_POLL_INTERVAL = "5m"
LEGACY_CONFLICT_STACK_NAMES = ("opencode", "opencode-deploy", "hermes", "hermes-deploy")
MANAGED_CONTAINER_NAMES = frozenset({"opencode", "openchamber", "hermes-agent"})

REQUIRED_STACK_VARS = (
    "OPENCODE_SERVER_PASSWORD",
    "OPENCHAMBER_UI_PASSWORD",
    "API_SERVER_KEY",
    "HERMES_DASHBOARD_BASIC_AUTH_PASSWORD",
)

OPTIONAL_STACK_VARS = (
    "OPENCODE_SERVER_USERNAME",
    "HERMES_DASHBOARD_BASIC_AUTH_USERNAME",
    "OPENCHAMBER_LAN_URL",
    "HF_TOKEN",
)

SECRET_VAR_NAMES = frozenset(
    {
        "OPENCODE_SERVER_PASSWORD",
        "OPENCHAMBER_UI_PASSWORD",
        "API_SERVER_KEY",
        "HERMES_DASHBOARD_BASIC_AUTH_PASSWORD",
        "HF_TOKEN",
    }
)


def load_dotenv(path: Path) -> dict[str, str]:
    """Parse a simple KEY=VALUE .env file without overriding existing os.environ."""
    parsed: dict[str, str] = {}
    if not path.is_file():
        return parsed
    for raw_line in path.read_text().splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        if key:
            parsed[key] = value
    return parsed


class PortainerError(RuntimeError):
    """Raised when a Portainer API call fails."""

    def __init__(self, message: str, status: int | None = None, details: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.details = details


class PortainerClient:
    """Minimal Portainer CE REST API client using urllib.request."""

    def __init__(self, base_url: str, api_token: str, verify_ssl: bool = True, timeout: int = 300) -> None:
        self.base_url = base_url.rstrip("/")
        if not self.base_url.endswith("/api"):
            self.api_url = f"{self.base_url}/api"
        else:
            self.api_url = self.base_url
        self.api_token = api_token
        self.timeout = timeout
        self.ssl_context = ssl.create_default_context() if verify_ssl else ssl._create_unverified_context()

    def request(
        self,
        method: str,
        path: str,
        query: dict[str, str | int] | None = None,
        body: dict | list | None = None,
    ) -> dict | list | None:
        url = f"{self.api_url}/{path.lstrip('/')}"
        if query:
            url = f"{url}?{urllib.parse.urlencode(query)}"

        headers = {
            "X-API-Key": self.api_token,
            "Accept": "application/json",
        }
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ssl_context) as resp:
                raw = resp.read().decode("utf-8").strip()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read().decode("utf-8").strip()
            except Exception:
                pass
            msg = err_body
            if err_body:
                try:
                    parsed = json.loads(err_body)
                    msg = parsed.get("details") or parsed.get("message") or err_body
                except json.JSONDecodeError:
                    pass
            raise PortainerError(
                f"Portainer API {method} {path} failed (HTTP {exc.code}): {msg or exc.reason}",
                status=exc.code,
                details=err_body,
            ) from exc
        except urllib.error.URLError as exc:
            raise PortainerError(f"Network error contacting {url}: {exc.reason}") from exc

    def list_endpoints(self) -> list[dict]:
        res = self.request("GET", "/endpoints")
        return res if isinstance(res, list) else []

    def list_stacks(self) -> list[dict]:
        res = self.request("GET", "/stacks")
        return res if isinstance(res, list) else []

    def get_stack(self, stack_id: int) -> dict:
        res = self.request("GET", f"/stacks/{stack_id}")
        return res if isinstance(res, dict) else {}

    def stop_stack(self, stack_id: int, endpoint_id: int) -> dict | None:
        res = self.request("POST", f"/stacks/{stack_id}/stop", query={"endpointId": endpoint_id})
        return res if isinstance(res, dict) else None

    def create_git_stack(self, endpoint_id: int, payload: dict) -> dict:
        res = self.request(
            "POST",
            "/stacks/create/standalone/repository",
            query={"endpointId": endpoint_id},
            body=payload,
        )
        return res if isinstance(res, dict) else {}

    def redeploy_git_stack(self, stack_id: int, endpoint_id: int, payload: dict) -> dict:
        res = self.request(
            "PUT",
            f"/stacks/{stack_id}/git/redeploy",
            query={"endpointId": endpoint_id},
            body=payload,
        )
        return res if isinstance(res, dict) else {}

    def list_stack_containers(self, endpoint_id: int, project_name: str) -> list[dict]:
        filters = json.dumps({"label": [f"com.docker.compose.project={project_name}"]})
        res = self.request(
            "GET",
            f"/endpoints/{endpoint_id}/docker/containers/json",
            query={"all": "true", "filters": filters},
        )
        return res if isinstance(res, list) else []

    def list_conflicting_containers(self, endpoint_id: int, target_project: str) -> list[dict]:
        res = self.request(
            "GET",
            f"/endpoints/{endpoint_id}/docker/containers/json",
            query={"all": "true"},
        )
        if not isinstance(res, list):
            return []
        conflicts: list[dict] = []
        for c in res:
            names = {n.lstrip("/") for n in c.get("Names", [])}
            if not (names & MANAGED_CONTAINER_NAMES):
                continue
            project = (c.get("Labels") or {}).get("com.docker.compose.project", "")
            if project != target_project:
                conflicts.append(c)
        return conflicts

    def remove_container(self, endpoint_id: int, container_id: str) -> None:
        self.request(
            "DELETE",
            f"/endpoints/{endpoint_id}/docker/containers/{container_id}",
            query={"force": "true"},
        )


def resolve_endpoint(endpoints: list[dict], target: str) -> dict:
    """Resolve an endpoint dict by numeric ID, exact name, or hostname prefix."""
    if target.isdigit():
        target_id = int(target)
        for ep in endpoints:
            if ep.get("Id") == target_id:
                return ep
        raise PortainerError(f"Endpoint ID {target_id} not found in Portainer.")

    lowered = target.lower()
    for ep in endpoints:
        name = str(ep.get("Name", "")).lower()
        if name == lowered or name.startswith(f"{lowered}."):
            return ep

    available = ", ".join(f"{e.get('Id')}:{e.get('Name')}" for e in endpoints) or "<none>"
    raise PortainerError(f"Could not resolve endpoint {target!r}. Available endpoints: {available}")


def merge_stack_env(
    existing_env: list[dict] | None,
    overrides: dict[str, str],
) -> list[dict[str, str]]:
    """Merge existing Portainer stack Env entries with non-empty local overrides."""
    merged: dict[str, str] = {}
    for item in existing_env or []:
        name = item.get("name")
        if name is not None and item.get("value") is not None:
            merged[str(name)] = str(item["value"])

    for key, val in overrides.items():
        if val != "":
            merged[key] = val

    return [{"name": k, "value": v} for k, v in merged.items()]


def redact_payload(payload: dict) -> dict:
    """Return a deep copy of payload with sensitive env values masked."""
    clone = json.loads(json.dumps(payload))
    for entry in clone.get("env", []):
        name = entry.get("name", "")
        val = entry.get("value", "")
        if name in SECRET_VAR_NAMES and val:
            entry["value"] = f"<redacted:{len(val)} chars>"
    if clone.get("repositoryPassword"):
        clone["repositoryPassword"] = "<redacted>"
    return clone


def format_timestamp(epoch: int | float | None) -> str:
    if not epoch:
        return "never"
    return datetime.fromtimestamp(epoch, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S UTC")


def collect_env_overrides(env_file: Path) -> dict[str, str]:
    file_vars = load_dotenv(env_file)
    overrides: dict[str, str] = {}
    for var in REQUIRED_STACK_VARS + OPTIONAL_STACK_VARS:
        val = os.environ.get(var, file_vars.get(var, ""))
        if val != "":
            overrides[var] = val
    return overrides


def print_containers(client: PortainerClient, endpoint_id: int, stack_name: str) -> None:
    try:
        containers = client.list_stack_containers(endpoint_id, stack_name)
    except PortainerError as exc:
        print(f"  Containers: could not query Docker proxy ({exc})")
        return

    if not containers:
        print("  Containers: none found for this stack")
        return

    print("  Containers:")
    for c in containers:
        names = ", ".join(n.lstrip("/") for n in c.get("Names", [])) or c.get("Id", "")[:12]
        state = c.get("State", "unknown")
        status = c.get("Status", "")
        image = c.get("Image", "")
        print(f"    • {names:<16} [{state}] {status}  ({image})")


def resolve_token(env_file: Path) -> str:
    file_vars = load_dotenv(env_file)
    for key in ("PORTAINER_TOKEN", "PORTAINER_API_KEY", "PORTAINER_ACCESS_TOKEN"):
        val = os.environ.get(key) or file_vars.get(key)
        if val:
            return val.strip()
    return ""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Manage the EvilCouncil local_ai_stack GitOps deployment in Portainer."
    )
    parser.add_argument(
        "action",
        nargs="?",
        default="deploy",
        choices=("deploy", "status"),
        help="'deploy' creates or redeploys the Git stack (default); 'status' inspects current state.",
    )
    parser.add_argument(
        "--url",
        default=os.environ.get("PORTAINER_URL", DEFAULT_PORTAINER_URL),
        help=f"Portainer base URL (default: {DEFAULT_PORTAINER_URL})",
    )
    parser.add_argument(
        "--endpoint",
        default=os.environ.get("PORTAINER_ENDPOINT", DEFAULT_ENDPOINT),
        help=f"Target endpoint name or ID (default: {DEFAULT_ENDPOINT}, e.g. 7 for cortana)",
    )
    parser.add_argument(
        "--stack-name",
        default=os.environ.get("PORTAINER_STACK_NAME", DEFAULT_STACK_NAME),
        help=f"Portainer stack name (default: {DEFAULT_STACK_NAME})",
    )
    parser.add_argument(
        "--repo-url",
        default=DEFAULT_REPO_URL,
        help=f"Git repository URL (default: {DEFAULT_REPO_URL})",
    )
    parser.add_argument(
        "--ref",
        default=DEFAULT_GIT_REF,
        help=f"Git reference name (default: {DEFAULT_GIT_REF})",
    )
    parser.add_argument(
        "--compose-file",
        default=DEFAULT_COMPOSE_FILE,
        help=f"Compose file path inside repository (default: {DEFAULT_COMPOSE_FILE})",
    )
    parser.add_argument(
        "--poll-interval",
        default=DEFAULT_POLL_INTERVAL,
        help=f"Portainer GitOps AutoUpdate polling interval on create (default: {DEFAULT_POLL_INTERVAL})",
    )
    parser.add_argument(
        "--env-file",
        type=Path,
        default=REPO_ROOT / ".env",
        help="Path to local .env file for stack variables and/or PORTAINER_TOKEN (default: ./.env)",
    )
    parser.add_argument(
        "--stop-legacy",
        action="store_true",
        help="Stop active legacy single-service stacks (e.g. 'opencode' stack 34) before deploying.",
    )
    parser.add_argument(
        "--no-pull",
        action="store_true",
        help="Do not force-pull images during redeploy.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Inspect Portainer and print the redacted payload without making changes.",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="Disable TLS certificate verification when connecting to Portainer.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    token = resolve_token(args.env_file)
    if not token:
        print(
            "Error: Portainer API token not found.\n"
            "Set PORTAINER_TOKEN (or PORTAINER_API_KEY) in your shell or in .env.",
            file=sys.stderr,
        )
        return 1

    client = PortainerClient(base_url=args.url, api_token=token, verify_ssl=not args.insecure)

    try:
        endpoints = client.list_endpoints()
        endpoint = resolve_endpoint(endpoints, str(args.endpoint))
        endpoint_id = int(endpoint["Id"])
        endpoint_name = endpoint.get("Name", str(endpoint_id))
        endpoint_status = endpoint.get("Status")  # 1 = up, 2 = down in Portainer CE

        print(
            f"Endpoint: {endpoint_name} (ID={endpoint_id}, "
            f"status={'online' if endpoint_status == 1 else f'offline/code={endpoint_status}'})"
        )
        if endpoint_status != 1 and args.action == "deploy" and not args.dry_run:
            print(
                f"Error: Portainer endpoint '{endpoint_name}' (ID={endpoint_id}) is currently offline. "
                "Verify the Portainer Agent is running on cortana before deploying.",
                file=sys.stderr,
            )
            return 1

        stacks = client.list_stacks()
        endpoint_stacks = [s for s in stacks if s.get("EndpointId") == endpoint_id]
        target_stack = next((s for s in endpoint_stacks if s.get("Name") == args.stack_name), None)
        legacy_active = [
            s
            for s in endpoint_stacks
            if s.get("Name") in LEGACY_CONFLICT_STACK_NAMES
            and s.get("Name") != args.stack_name
            and s.get("Status") == 1
        ]

        if args.action == "status":
            if not target_stack:
                print(f"Stack '{args.stack_name}': NOT DEPLOYED on {endpoint_name}")
            else:
                st_label = "active" if target_stack.get("Status") == 1 else "inactive"
                updated = format_timestamp(target_stack.get("UpdateDate") or target_stack.get("CreationDate"))
                print(
                    f"Stack '{args.stack_name}': ID={target_stack['Id']}  "
                    f"status={st_label}  updated={updated}"
                )
                print_containers(client, endpoint_id, args.stack_name)

            if legacy_active:
                names = ", ".join(f"{s['Name']} (ID={s['Id']})" for s in legacy_active)
                print(f"Legacy active stacks on {endpoint_name}: {names}")
            return 0

        # Deploy mode (create or redeploy)
        if legacy_active:
            names = ", ".join(f"{s['Name']} (ID={s['Id']})" for s in legacy_active)
            if args.stop_legacy:
                for leg in legacy_active:
                    if args.dry_run:
                        print(f"[dry-run] Would stop legacy stack '{leg['Name']}' (ID={leg['Id']})")
                    else:
                        print(f"Stopping legacy stack '{leg['Name']}' (ID={leg['Id']}) to free ports/container names...")
                        client.stop_stack(int(leg["Id"]), endpoint_id)
            else:
                print(
                    f"Warning: legacy stack(s) still active on {endpoint_name}: {names}.\n"
                    "  Pass --stop-legacy to stop them automatically so port 4096 / container 'opencode' do not conflict.",
                    file=sys.stderr,
                )

        conflicts = client.list_conflicting_containers(endpoint_id, args.stack_name)
        if conflicts:
            conflict_names = ", ".join(
                "/".join(n.lstrip("/") for n in c.get("Names", [])) for c in conflicts
            )
            if args.stop_legacy:
                for c in conflicts:
                    cname = "/".join(n.lstrip("/") for n in c.get("Names", [])) or c["Id"][:12]
                    if args.dry_run:
                        print(f"[dry-run] Would stop & remove conflicting container '{cname}'")
                    else:
                        print(f"Stopping & removing conflicting legacy container '{cname}'...")
                        client.remove_container(endpoint_id, c["Id"])
            else:
                print(
                    f"Warning: conflicting non-stack container(s) exist on {endpoint_name}: {conflict_names}.\n"
                    "  Pass --stop-legacy to remove them before deploying.",
                    file=sys.stderr,
                )

        overrides = collect_env_overrides(args.env_file)

        if target_stack is None:
            # Creating brand-new GitOps stack
            missing = [k for k in REQUIRED_STACK_VARS if not overrides.get(k)]
            if missing:
                print(
                    "Error: Creating a new stack requires the following variables in your shell or .env:\n"
                    + "\n".join(f"  - {m}" for m in missing),
                    file=sys.stderr,
                )
                return 1

            env_list = merge_stack_env(None, overrides)
            create_payload = {
                "name": args.stack_name,
                "repositoryURL": args.repo_url,
                "repositoryReferenceName": args.ref,
                "composeFile": args.compose_file,
                "repositoryAuthentication": False,
                "tlsskipVerify": False,
                "env": env_list,
                "autoUpdate": {
                    "interval": args.poll_interval,
                    "forceUpdate": False,
                    "forcePullImage": True,
                },
            }

            if args.dry_run:
                print(f"[dry-run] POST /api/stacks/create/standalone/repository?endpointId={endpoint_id}")
                print(json.dumps(redact_payload(create_payload), indent=2))
                return 0

            print(f"Creating stack '{args.stack_name}' on {endpoint_name} from {args.repo_url} ({args.ref})...")
            created = client.create_git_stack(endpoint_id, create_payload)
            print(f"Created stack '{args.stack_name}' (ID={created.get('Id')}).")
            print_containers(client, endpoint_id, args.stack_name)
            return 0

        # Redeploying existing GitOps stack
        stack_id = int(target_stack["Id"])
        full_stack = client.get_stack(stack_id)
        merged_env = merge_stack_env(full_stack.get("Env"), overrides)
        present_names = {item["name"] for item in merged_env if item.get("value")}
        missing = [k for k in REQUIRED_STACK_VARS if k not in present_names]
        if missing:
            print(
                f"Error: Stack '{args.stack_name}' (ID={stack_id}) is missing required variables: "
                + ", ".join(missing),
                file=sys.stderr,
            )
            return 1

        redeploy_payload = {
            "env": merged_env,
            "prune": True,
            "pullImage": not args.no_pull,
            "repositoryAuthentication": False,
            "repositoryReferenceName": args.ref,
        }

        if args.dry_run:
            print(f"[dry-run] PUT /api/stacks/{stack_id}/git/redeploy?endpointId={endpoint_id}")
            print(json.dumps(redact_payload(redeploy_payload), indent=2))
            return 0

        print(f"Redeploying stack '{args.stack_name}' (ID={stack_id}) on {endpoint_name}...")
        updated = client.redeploy_git_stack(stack_id, endpoint_id, redeploy_payload)
        updated_ts = format_timestamp(updated.get("UpdateDate"))
        print(f"Redeploy complete (ID={stack_id}, updated={updated_ts}).")
        print_containers(client, endpoint_id, args.stack_name)
        return 0

    except PortainerError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
