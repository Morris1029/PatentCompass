"""Editable semantic diagrams compile to data-only ECharts graphics."""
from collections import defaultdict
import textwrap
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .contracts import CapabilityError


class DiagramNode(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=100)
    label: str = Field(min_length=1, max_length=100)
    text: str = Field(default="", max_length=500)


class DiagramEdge(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source: str
    target: str
    label: str = Field(default="", max_length=80)


class DiagramSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["tree", "flow", "roadmap"]
    title: str = Field(default="", max_length=200)
    nodes: list[DiagramNode] = Field(min_length=1, max_length=48)
    edges: list[DiagramEdge] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def references(self):
        ids = {node.id for node in self.nodes}
        if len(ids) != len(self.nodes):
            raise ValueError("结构图节点标识不能重复")
        if any(edge.source not in ids or edge.target not in ids or edge.source == edge.target for edge in self.edges):
            raise ValueError("结构图连线必须引用两个不同的已知节点")
        return self


def build_diagram(spec):
    spec = DiagramSpec.model_validate(spec)
    edges = spec.edges or ([DiagramEdge(source=a.id, target=b.id) for a, b in zip(spec.nodes, spec.nodes[1:])]
                           if spec.kind == "roadmap" else [])
    levels, incoming = {node.id: 0 for node in spec.nodes}, defaultdict(list)
    for edge in edges:
        incoming[edge.target].append(edge.source)
    for index in range(len(spec.nodes)):
        changed = False
        for node in spec.nodes:
            level = max((levels[parent] + 1 for parent in incoming[node.id]), default=0)
            if level != levels[node.id]:
                levels[node.id], changed = level, True
        if not changed:
            break
    else:
        raise CapabilityError(422, "DIAGRAM_CYCLE", "结构图存在循环依赖，请调整连线")
    layers = defaultdict(list)
    for node in spec.nodes:
        layers[levels[node.id]].append(node)
    columns, rows = max(layers) + 1, max(map(len, layers.values()))
    if columns > 10 or rows > 10:
        raise CapabilityError(422, "DIAGRAM_TOO_DENSE", "结构图层级或同层节点过多，请拆分为多张图")
    cell_width, cell_height = 330, 330
    width, height = max(1200, columns * cell_width + 80), max(640, rows * cell_height + 120)
    positions = {node.id: (50 + level * cell_width, 100 + index * cell_height)
                 for level, nodes in layers.items() for index, node in enumerate(nodes)}
    graphics = []
    for edge in edges:
        x1, y1 = positions[edge.source]
        x2, y2 = positions[edge.target]
        graphics.append({"type": "line", "shape": {"x1": x1 + 270, "y1": y1 + 100, "x2": x2, "y2": y2 + 100},
                         "style": {"stroke": "#689394", "lineWidth": 2}, "z": 1})
        graphics.append({"type": "polygon", "shape": {"points": [[x2, y2 + 100], [x2 - 9, y2 + 95], [x2 - 9, y2 + 105]]},
                         "style": {"fill": "#689394"}, "z": 2})
        if edge.label:
            graphics.append({"type": "text", "left": (x1 + 270 + x2) / 2, "top": (y1 + y2) / 2 + 70,
                             "style": {"text": edge.label, "fontSize": 14, "fill": "#4d686b"}, "z": 3})
    for node in spec.nodes:
        x, y = positions[node.id]
        label = "\n".join(textwrap.wrap(node.label, 12))
        details = "\n".join(textwrap.wrap(node.text, 14))
        lines = len(label.splitlines()) + len(details.splitlines())
        if lines > 11 or 30 + len(label.splitlines()) * 26 + len(details.splitlines()) * 22 > 262:
            raise CapabilityError(422, "DIAGRAM_TEXT_TOO_LONG", "节点文字过长，请精简或拆分节点")
        graphics.extend([
            {"type": "rect", "shape": {"x": x, "y": y, "width": 270, "height": 280, "r": 12},
             "style": {"fill": "#f1f7f7", "stroke": "#8cb5b2", "lineWidth": 2}, "z": 4},
            {"type": "text", "left": x + 18, "top": y + 20, "style": {"text": label, "fontSize": 19,
                "fontWeight": "bold", "lineHeight": 26, "fill": "#174e53"}, "z": 5},
            {"type": "text", "left": x + 18, "top": y + 30 + len(label.splitlines()) * 26,
             "style": {"text": details, "fontSize": 16, "lineHeight": 22, "fill": "#304b50"}, "z": 5},
        ])
    return {"width": width, "height": height, "option": {"animation": False, "backgroundColor": "#ffffff",
            "title": {"text": spec.title, "left": "center", "top": 20}, "graphic": graphics}}
