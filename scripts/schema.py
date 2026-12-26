"""Regenerate editor schemas from the same models used by the controller."""

import json
from pathlib import Path

from preview.settings import App, Policy

for name, model in (("preview", App), ("policy", Policy)):
    schema = {"$schema": "https://json-schema.org/draft/2020-12/schema", **model.model_json_schema()}
    Path("config", name + ".schema.json").write_text(
        json.dumps(schema, indent=2) + "\n", encoding="utf-8"
    )
