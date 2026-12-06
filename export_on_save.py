"""
Callbacks for an Execute DAT named `export_on_save`, placed in the same COMP as
the `export_network` Text DAT. Re-runs the export after the project is saved.

Setup (Execute DAT `export_on_save`):
    1. Paste this file's contents into the DAT.
    2. Turn on the Execute DAT's `active` toggle and the toggle for the
       project-save callback on its Execute page.

Behaviour:
    - After each save, op('export_network').run() is called once.
    - Read-only with respect to the project: no storage, parameters or DATs are written.
    - The helper is excluded from the export by name (ALSO_EXCLUDE_NAMES in export_network.py).

onProjectPostSave runs after the file is written, so the export never slows or
interferes with the save itself. To export just before the save instead, rename
the function to onProjectPreSave.

If the DAT holding the exporter has a different name, change EXPORT_DAT_NAME.
"""

EXPORT_DAT_NAME = 'export_network'


def onProjectPostSave():
    exporter = op(EXPORT_DAT_NAME)
    if exporter is not None:
        exporter.run()
    return
