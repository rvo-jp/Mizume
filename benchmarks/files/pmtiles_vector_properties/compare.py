"""Compare the published property projection with the Mapbox Protobuf schema."""
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import struct

from mapbox_vector_tile.Mapbox.vector_tile_pb2 import tile


FORMATS = {"float": ">f", "double": ">d"}


def storable(kind, value):
    if kind in FORMATS:
        return struct.pack(FORMATS[kind], value).hex()
    if kind in ("int", "uint", "sint"):
        return str(value)
    return value


def reference(raw, selected_layer, selected_key):
    original = tile.FromString(raw)
    if not original.IsInitialized():
        raise ValueError("the generated schema could not decode the complete vector tile")
    layers = {layer.name: layer for layer in original.layers}
    if len(layers) != len(original.layers):
        raise ValueError("layer names are ambiguous")
    layer = layers[selected_layer]
    for index, feature in enumerate(layer.features):
        selected = None
        tags = iter(feature.tags)
        for raw_key, raw_value in zip(tags, tags, strict=True):
            key, value = layer.keys[raw_key], layer.values[raw_value]
            if key != selected_key:
                continue
            if selected is not None:
                raise ValueError("attribute name is ambiguous")
            (field, contents), = value.ListFields()
            kind = field.name.removesuffix("_value")
            selected = {"kind": kind, "value": storable(kind, contents)}
        yield {"index": index, "id": str(feature.id) if feature.HasField("id") else None,
               "property": selected}


def grade(raw, layer, attribute, report):
    wanted = list(reference(raw, layer, attribute))
    content = Path(report).read_bytes()
    records = content.decode("utf-8").split("\n")
    if records.pop() != "":
        raise ValueError("the report ends without a line terminator")
    actual = [json.loads(row) for row in records]
    if wanted != actual:
        raise ValueError(f"the {layer}.{attribute} projection disagrees with Protobuf")
    present = [row["property"] for row in wanted if row["property"] is not None]
    return {"rows": len(actual), "missing": len(actual) - len(present),
            "types": dict(Counter(item["kind"] for item in present)),
            "report_sha256": sha256(content).hexdigest()}
