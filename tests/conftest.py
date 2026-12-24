from pathlib import Path

import pytest

from boards import FORMATS, saved_by


@pytest.fixture(params=FORMATS, ids="KiCad {}".format)
def each_kicad(request, monkeypatch):
    """Runs a test once for each KiCad, with every board it writes written in the format of that KiCad."""
    write = Path.write_text

    def write_text(self, data, *args, **kw):
        return write(self, saved_by(data, request.param) if self.suffix == ".kicad_pcb" else data, *args, **kw)
    monkeypatch.setattr(Path, "write_text", write_text)
    return request.param
