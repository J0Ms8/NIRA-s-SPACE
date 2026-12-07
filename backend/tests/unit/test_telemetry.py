import pytest

from app.observability import telemetry


def test_parse_nvidia_smi_csv_reports_measured_rtx_5050() -> None:
    sample = "0, NVIDIA GeForce RTX 5050 Laptop GPU, 8151, 121, 8030, 0, 45, 621.24\n"
    gpus = telemetry.parse_nvidia_smi_csv(sample)

    assert len(gpus) == 1
    gpu = gpus[0]
    assert gpu.name == "NVIDIA GeForce RTX 5050 Laptop GPU"
    assert gpu.vram_total_mib.value == 8151
    assert gpu.vram_total_mib.source == "measured"
    assert gpu.vram_used_mib.value == 121
    assert gpu.temperature_c.value == 45
    assert "H200" not in gpu.name


def test_probe_local_gpus_unavailable_when_binary_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(telemetry.shutil, "which", lambda _name: None)
    gpus, status, note = telemetry.probe_local_gpus()

    assert gpus == []
    assert status == "unavailable"
    assert note is not None


async def test_probe_ollama_reports_unavailable_when_unreachable() -> None:
    # Port 65432 is closed; probe must degrade cleanly without raising
    res = await telemetry.probe_ollama("http://127.0.0.1:65432")
    assert res.name == "ollama"
    assert res.status == "unavailable"
    assert res.source == "unavailable"
