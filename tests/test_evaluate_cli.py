import json
import runpy
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

SCRIPT = Path(__file__).parents[1] / "scripts" / "03_evaluate.py"


@pytest.mark.parametrize("revision", [None, "override-revision"])
def test_model_override_records_only_its_own_revision(tmp_path, monkeypatch, revision):
    model_id = "example/override-model"
    model_path = tmp_path / "snapshot"
    snapshot_download = Mock(return_value=str(model_path))
    tokenizer = Mock()
    chat_dataset = Mock()
    chat_dataset.return_value.process.return_value = ([], 0)
    tokenizer.apply_chat_template.return_value = []
    mlx_core = SimpleNamespace(random=SimpleNamespace(seed=Mock()))
    modules = {
        "huggingface_hub": SimpleNamespace(snapshot_download=snapshot_download),
        "mlx": SimpleNamespace(core=mlx_core),
        "mlx.core": mlx_core,
        "mlx_lm": SimpleNamespace(
            load=Mock(return_value=(None, tokenizer)), stream_generate=Mock(return_value=[])
        ),
        "mlx_lm.sample_utils": SimpleNamespace(make_sampler=Mock()),
        "mlx_lm.tuner.datasets": SimpleNamespace(ChatDataset=chat_dataset),
        "mlx_lm.utils": SimpleNamespace(load_tokenizer=Mock(return_value=tokenizer)),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)

    preset = tmp_path / "preset.yaml"
    preset.write_text(
        "model: example/preset-model\npissa_source_revision: preset-pin\ndisable_thinking: false\n",
        encoding="utf-8",
    )
    target = {"log_source": "linux_auth", "triage": {"verdict": "benign"}}
    messages = [
        {"role": "system", "content": "Triage the log."},
        {"role": "user", "content": "Example log"},
        {"role": "assistant", "content": json.dumps(target)},
    ]
    (tmp_path / "valid.jsonl").write_text(json.dumps({"messages": messages}) + "\n", encoding="utf-8")
    argv = [
        str(SCRIPT),
        "--run-id",
        "override",
        "--preset",
        str(preset),
        "--model",
        model_id,
        "--data",
        str(tmp_path),
        "--runs-dir",
        str(tmp_path),
    ]
    if revision is not None:
        argv += ["--revision", revision]
    monkeypatch.setattr(sys, "argv", argv)

    assert runpy.run_path(str(SCRIPT))["main"]() == 0
    assert snapshot_download.call_args.args == (model_id,)
    assert snapshot_download.call_args.kwargs["revision"] == revision
    provenance = json.loads((tmp_path / "override" / "config-efetiva.json").read_text())
    assert provenance["model"] == model_id
    assert provenance["source_revision"] == revision
