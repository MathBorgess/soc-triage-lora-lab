import os
import subprocess
from pathlib import Path

import pytest

LAUNCHER = Path(__file__).resolve().parents[1] / "gce" / "01_rodar_teste.sh"


@pytest.mark.parametrize("failed_upload", ["files", "prompts"])
def test_failed_input_upload_prevents_instance_creation(tmp_path, failed_upload):
    config = tmp_path / "gce.env"
    config.write_text("GCP_PROJETO=test\nGCP_BUCKET=test\nGCP_ZONA_L4=test-zone\n", encoding="utf-8")
    prompts = tmp_path / "prompts.jsonl"
    prompts.write_text("{}\n", encoding="utf-8")
    calls_file = tmp_path / "gcloud-calls"
    gcloud = tmp_path / "gcloud"
    gcloud.write_text(
        """#!/usr/bin/env bash
printf '%s %s %s\n' "$1" "$2" "${3:-}" >> "$GCLOUD_CALLS"
case "$1 $2" in
  "storage cp")
    case "${@: -1}" in
      */entrada/) upload=files ;;
      */entrada/prompts.jsonl) upload=prompts ;;
      *) exit 99 ;;
    esac
    [[ "$upload" != "$FAILED_UPLOAD" ]]
    ;;
  *) exit 99 ;;
esac
""",
        encoding="utf-8",
    )
    gcloud.chmod(0o755)

    result = subprocess.run(
        ["bash", str(LAUNCHER), "e4b-l4", str(tmp_path / "out")],
        env={
            "PATH": f"{tmp_path}{os.pathsep}{os.defpath}",
            "ENV_GCE": str(config),
            "IMAGEM_FAMILIA": "test-image",
            "PROMPTS": str(prompts),
            "GCLOUD_CALLS": str(calls_file),
            "FAILED_UPLOAD": failed_upload,
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )

    calls = calls_file.read_text(encoding="utf-8").splitlines()
    assert "compute instances create" not in calls
    assert calls == ["storage cp -q"] * (1 if failed_upload == "files" else 2)
    assert result.returncode != 0
    assert "VM não será criada" in result.stdout + result.stderr
