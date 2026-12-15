"""Shellcheck the bash `run:` blocks of the composite actions.

actionlint checks workflows only, so the shell in .github/actions/*/action.yaml
would otherwise go unchecked. Each `${{ ... }}` expression is replaced with a
plain word first, as actionlint does for workflows.
"""

import importlib
import pathlib
import re
import subprocess
import sys
import tempfile

# lint.yaml runs this with `uv --with pyyaml`. Imported by name so the type
# check passes whether or not PyYAML is installed where it runs.
yaml = importlib.import_module("yaml")

EXPR = re.compile(r"\$\{\{.*?\}\}", re.DOTALL)


def main() -> int:
    failed = False
    for action in sorted(pathlib.Path(".github/actions").glob("*/action.y*ml")):
        steps = (yaml.safe_load(action.read_text()).get("runs") or {}).get("steps") or []
        for i, step in enumerate(steps):
            if "run" not in step or step.get("shell") != "bash":
                continue
            script = EXPR.sub("EXPR", step["run"])
            with tempfile.NamedTemporaryFile("w", suffix=".sh") as f:
                f.write(script)
                f.flush()
                r = subprocess.run(
                    ["shellcheck", "--shell=bash", "--severity=warning", "--exclude=SC2154", f.name],
                    check=False,
                    capture_output=True,
                    text=True,
                )
            if r.returncode != 0:
                failed = True
                name = step.get("name") or step.get("id") or f"step {i + 1}"
                print(f"{action}: {name}")
                print(r.stdout.replace(f.name, str(action)))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
