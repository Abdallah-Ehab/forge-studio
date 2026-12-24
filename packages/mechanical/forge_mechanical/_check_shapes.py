"""Runs inside the sandbox: opens and measures shapes from a project file. /job/input is a ZIP."""

import zipfile

from build123d import Box, import_brep

from forge_mechanical.trial import try_out


def build():
    with zipfile.ZipFile("/job/input") as archive:
        for name in archive.namelist():
            with open("/tmp/shape.brep", "wb") as out:
                out.write(archive.read(name))
            try:
                shape = import_brep("/tmp/shape.brep")
                if not shape.solids():
                    raise ValueError("no solid")
                try_out(shape)
            except Exception as exc:
                raise ValueError(f"{name} is damaged") from exc
    return Box(1, 1, 1)
