"""Fill the Kubernetes templates (k8s/*.yaml) from the Terraform outputs. Standard library only.

    python3 deploy/scratch/render.py --tag <image tag>          # writes deploy/scratch/k8s/out/ (gitignored)

Every ${NAME} in a template must have a value, or nothing is written (string.Template.substitute is strict).
None of the values is a secret: client ids, a key id (a URL), host and image names.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from string import Template

HERE = Path(__file__).resolve().parent
TEMPLATES = HERE / "k8s"
OUT = TEMPLATES / "out"


def terraform_outputs() -> dict:
    raw = subprocess.run(["terraform", f"-chdir={HERE / 'terraform'}", "output", "-json"], check=True, capture_output=True, text=True).stdout
    return {k: v["value"] for k, v in json.loads(raw).items()}


def values(tf: dict, tag: str) -> dict[str, str]:
    ids = tf["workload_client_ids"]
    acr = tf["acr_login_server"]
    return {
        "NAMESPACE": tf["namespace"],
        "APP_IMAGE": f"{acr}/goal-coach:{tag}",
        "PROBE_IMAGE": f"{acr}/goals-infra-probe:{tag}",
        "CLIENT_ID_WEB": ids["goals-web"],
        "CLIENT_ID_REFRESH": ids["goals-refresh"],
        "CLIENT_ID_NUDGE": ids["goals-nudge"],
        "CLIENT_ID_MIGRATE": ids["goals-migrate"],
        "SF_KEY_ID": tf["sf_signing_key_id"],
        "SQL_SERVER": tf["sql_server_fqdn"],
        "SQL_DATABASE": tf["sql_database"],
    }


def render(vals: dict[str, str], out: Path = OUT) -> list[Path]:
    rendered = {p.name: Template(p.read_text()).substitute(vals) for p in sorted(TEMPLATES.glob("*.yaml"))}
    out.mkdir(exist_ok=True)
    written = []
    for name, text in rendered.items():
        (out / name).write_text(text)
        written.append(out / name)
    return written


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tag", required=True, help="image tag pushed with az acr build (both images use it)")
    args = parser.parse_args()
    try:
        written = render(values(terraform_outputs(), args.tag))
    except KeyError as e:
        print(f"missing value for {e}: run `terraform apply` first, or add it to values()", file=sys.stderr)
        return 1
    for p in written:
        print(p.relative_to(HERE))
    return 0


if __name__ == "__main__":
    sys.exit(main())
