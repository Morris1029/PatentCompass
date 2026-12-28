"""A deterministic, evidence-checked HTTP fixture for resource-capacity tests.

It implements the small Responses and Embeddings surface exercised by PatentCompass
classification and indexing. The vocabulary is intentionally conservative and is not
a scientific classification model. Unknown prompts fail rather than returning fake output.
"""

import argparse
import hashlib
import json
import math
import re
import struct
from collections import Counter, defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock


DIMENSIONS = ("elements", "methods", "scenarios")
RULES = {
    "elements": {
        "电池": ("电池", "battery", "batteries", "電池", "배터리"),
        "传感器": ("传感器", "sensor", "センサ", "센서"),
        "电极": ("电极", "電極", "electrode", "전극"),
        "光学镜片": ("透镜", "レンズ", "lens", "렌즈"),
        "半导体": ("半导体", "半導体", "semiconductor", "반도체"),
        "电机": ("电机", "電動機", "motor", "모터"),
        "天线": ("天线", "antenna", "アンテナ", "안테나"),
        "显示屏": ("显示屏", "display panel", "display screen", "表示パネル", "디스플레이 패널"),
        "摄像设备": ("摄像头", "相机", "camera", "カメラ", "카메라"),
        "阀门": ("阀门", "valve", "バルブ", "밸브"),
        "泵": ("泵", "pump", "ポンプ", "펌프"),
        "聚合物": ("聚合物", "polymer", "ポリマー", "고분자"),
        "滤膜": ("滤膜", "filter membrane", "filtration membrane", "ろ過膜", "여과막"),
        "处理器": ("处理器", "processor", "プロセッサ", "프로세서"),
        "存储器": ("存储器", "memory device", "記憶装置", "메모리 장치"),
        "密封件": ("密封件", "seal member", "sealing member", "シール部材", "밀봉 부재"),
        "电容器": ("电容器", "capacitor", "コンデンサ", "커패시터"),
        "光纤": ("光纤", "optical fiber", "optical fibre", "光ファイバ", "광섬유"),
    },
    "methods": {
        "图像识别": ("图像识别", "image recognition", "画像認識", "영상 인식"),
        "图像处理": ("图像处理", "image processing", "画像処理", "영상 처리"),
        "电池充电": ("电池充电", "battery charging", "charging a battery", "電池の充電", "배터리 충전"),
        "无线数据传输": ("无线传输", "wireless data transmission", "transmitting data wirelessly", "無線伝送"),
        "温度调节": ("温度调节", "温度控制", "temperature control", "regulating the temperature", "温度制御", "온도 제어"),
        "信号处理": ("信号处理", "signal processing", "信号処理", "신호 처리"),
        "信号滤波": ("信号滤波", "signal filtering", "filtering the signal", "信号フィルタリング"),
        "目标检测": ("目标检测", "object detection", "物体検出", "객체 탐지"),
        "数据加密": ("数据加密", "data encryption", "encrypting data", "データ暗号化", "데이터 암호화"),
        "位置测量": ("位置测量", "测量位置", "position measurement", "measuring the position", "位置測定"),
        "温度测量": ("温度测量", "测量温度", "temperature measurement", "measuring the temperature", "温度測定"),
        "材料沉积": ("薄膜沉积", "蒸气沉积", "vapor deposition", "thin film deposition", "薄膜堆積"),
        "表面涂覆": ("表面涂覆", "surface coating", "coating the surface", "表面コーティング"),
        "液体过滤": ("液体过滤", "水过滤", "water filtration", "filtering water", "液体濾過"),
        "路径规划": ("路径规划", "path planning", "route planning", "経路計画", "경로 계획"),
        "电流检测": ("电流检测", "current detection", "detecting the current", "電流検出"),
        "制动控制": ("制动控制", "brake control", "braking control", "ブレーキ制御"),
        "气体分离": ("气体分离", "gas separation", "separating gas", "ガス分離"),
    },
    "scenarios": {
        "无线通信": ("无线通信", "wireless communication", "無線通信", "무선 통신"),
        "交通车辆": ("车辆", "vehicle", "車両", "차량"),
        "无人机": ("无人机", "unmanned aerial vehicle", "drone", "無人航空機"),
        "能源存储": ("储能", "energy storage", "蓄エネルギー", "에너지 저장"),
        "医疗诊断": ("医疗诊断", "medical diagnosis", "medical diagnostic", "医療診断"),
        "污水处理": ("污水处理", "wastewater treatment", "sewage treatment", "排水処理"),
        "电动汽车": ("电动汽车", "electric vehicle", "電気自動車", "전기 자동차"),
        "工业制造": ("manufacturing apparatus", "manufacturing equipment", "制造设备", "製造装置"),
        "光伏发电": ("光伏", "photovoltaic", "solar power generation", "太陽光発電"),
        "移动终端": ("移动终端", "mobile terminal", "mobile device", "携帯端末", "모바일 단말"),
        "半导体制造": ("半导体制造", "semiconductor manufacturing", "半導体製造"),
        "空调制冷": ("空调", "air conditioning", "air conditioner", "空気調和"),
        "液体净化": ("净水", "water purification", "water treatment", "水処理"),
        "检测监测": ("monitoring system", "monitoring apparatus", "监测系统", "監視システム"),
        "视频处理": ("视频处理", "video processing", "映像処理", "영상 처리"),
        "计算存储": ("data storage system", "数据存储系统", "データ格納システム"),
    },
}


def compile_rules():
    compiled = {}
    for dimension, groups in RULES.items():
        patterns = []
        for label, terms in groups.items():
            for term in terms:
                escaped = re.escape(term)
                if term.isascii():
                    escaped = r"(?<![A-Za-z0-9])" + escaped + r"(?![A-Za-z0-9])"
                patterns.append((label, re.compile(escaped, re.IGNORECASE)))
        compiled[dimension] = patterns
    return compiled


PATTERNS = compile_rules()


def find_hit(text, dimension, labels=None):
    if not isinstance(text, str):
        return None
    matches = []
    for label, pattern in PATTERNS[dimension]:
        if labels is not None and label not in labels:
            continue
        match = pattern.search(text)
        if match:
            matches.append((match.start(), -len(match.group()), label, match))
    if not matches:
        return None
    _, _, label, match = min(matches, key=lambda value: value[:3])
    return label, match


def extraction(record):
    answer = {"id": record["id"]}
    for dimension in DIMENSIONS:
        answer[dimension] = []
        for field in ("title", "abstract"):
            source = record.get(field, "")
            hit = find_hit(source, dimension)
            if not hit or len(source.strip()) < 5:
                continue
            label, match = hit
            quote = source[max(0, match.start() - 32): min(len(source), match.end() + 48)].strip()
            if len(quote) >= 5:
                answer[dimension] = [{"label": label, "field": field, "quote": quote, "confidence": .9}]
                break
    return answer


def snippet_choice(snippets, dimension, labels=None):
    for source, text in snippets.items():
        hit = find_hit(text, dimension, labels)
        if hit:
            label, match = hit
            anchor = match.group()
            if len(anchor.strip()) >= 2:
                return label, source, anchor
    return None


def taxonomy(payload):
    for dimension in DIMENSIONS:
        if isinstance(payload.get(dimension), list):
            groups = defaultdict(list)
            for item in payload[dimension]:
                groups[item["label"]].append(item["id"])
            return {dimension: [{"label": name, "members": members} for name, members in sorted(groups.items())]}, "taxonomy"
    raise ValueError("unknown taxonomy schema")


def respond(payload):
    records = payload.get("records")
    if isinstance(records, list) and records:
        if "title" in records[0] and "abstract" in records[0]:
            return {"records": [extraction(record) for record in records]}, "extraction", len(records)
        if "snippets" in records[0]:
            result = []
            for record in records:
                row = {"id": record["id"]}
                for dimension in record["requested_dimensions"]:
                    hit = snippet_choice(record["snippets"], dimension)
                    row[dimension] = ([{"label": hit[0], "source_id": hit[1], "anchor": hit[2], "confidence": .9}]
                                      if hit else [])
                result.append(row)
            return {"records": result}, "gap-review", len(records)
        if "requested" in records[0] and "themes" in payload:
            result = []
            for record in records:
                row = {"id": record["id"]}
                for dimension in record["requested"]:
                    names = {name: key for key, name in payload["themes"].get(dimension, {}).items()}
                    hit = snippet_choice(record["sources"], dimension, names)
                    row[dimension] = ({"label": hit[0], "source": hit[1], "anchor": hit[2],
                                       "theme": names[hit[0]], "confidence": .9} if hit else None)
                result.append(row)
            return {"records": result}, "hybrid-review", len(records)
    evidence = payload.get("evidence")
    if isinstance(evidence, dict) and "themes" in payload:
        answers = {}
        for key, item in evidence.items():
            names = {name: identifier for identifier, name in payload["themes"].get(item["dimension"], {}).items()}
            label = item["label"]
            answers[key] = ([names[label]] if label in names and find_hit(item["quote"], item["dimension"], [label]) else [])
        return {"answers": answers}, "blind-review", len(evidence)
    if payload.get("mode") == "design":
        return {"themes": sorted(set(payload["labels"]))}, "taxonomy-design", len(payload["labels"])
    if payload.get("mode") == "assign":
        names = {name: key for key, name in payload["themes"].items()}
        groups = defaultdict(list)
        for key, label in payload["labels"].items():
            if label in names:
                groups[names[label]].append(key)
        return {"groups": [{"theme": key, "members": members} for key, members in groups.items()]}, "taxonomy-assignment", len(payload["labels"])
    if "missing" in payload:
        names = {name: key for key, name in payload["themes"].items()}
        return {"matches": [{"id": key, "theme": names[label], "confidence": .9}
                            for key, label in payload["missing"].items() if label in names]}, "taxonomy-missing", len(payload["missing"])
    if "groups" in payload and isinstance(payload["themes"], list):
        changes = []
        for source, members in payload["groups"].items():
            for item in members:
                name = item["member"]
                if name != source and name in payload["themes"] and any(find_hit(quote, payload["dimension"], [name]) for quote in item["quotes"]):
                    changes.append({"member": name, "source": source, "target": name, "confidence": .95})
        return {"changes": changes}, "taxonomy-audit", sum(map(len, payload["groups"].values()))
    if "dimension" in payload and isinstance(payload.get("items"), list):
        accepted = [item["member"] for item in payload["items"] if item.get("target") == item["member"] and
                    any(find_hit(quote, payload["dimension"], [item["member"]]) for quote in item.get("quotes", []))]
        return {"accepted": accepted}, "taxonomy-audit-confirmation", len(payload["items"])
    if "dimension" in payload and isinstance(payload.get("items"), dict) and "themes" in payload:
        names = {name: key for key, name in payload["themes"].items()}
        changes = {key: names[item["label"]] for key, item in payload["items"].items()
                   if item["label"] != item["parent"] and item["label"] in names and
                   find_hit(item["quote"], payload["dimension"], [item["label"]])}
        return {"changes": changes}, "outlier-review", len(payload["items"])
    if "dimension" in payload and "quotes" in payload:
        return {"groups": []}, "unmapped-review", len(payload["quotes"])
    value, kind = taxonomy(payload)
    return value, kind, sum(len(groups) for groups in value.values())


def vector(text, dimension):
    digest = hashlib.shake_256(text.encode("utf-8")).digest(dimension * 2)
    return [round(value / 32768, 6) for value, in struct.iter_unpack("<h", digest)]


class FixtureServer(ThreadingHTTPServer):
    def __init__(self, address, token, dimension, replay):
        super().__init__(address, Handler)
        self.token = token
        self.dimension = dimension
        self.replay = replay
        self.metrics = Counter()
        self.metrics_lock = Lock()

    def note(self, kind, count):
        with self.metrics_lock:
            self.metrics[f"{kind}.requests"] += 1
            self.metrics[f"{kind}.items"] += count


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_):
        # Prompts and source records are deliberately omitted from fixture logs.
        pass

    def send_json(self, status, value):
        body = json.dumps(value, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self.send_json(200, {"status": "ok", "fixture": "deterministic-evidence-replay", "dimension": self.server.dimension})
        elif self.path == "/metrics":
            with self.server.metrics_lock:
                metrics = dict(self.server.metrics)
            self.send_json(200, metrics)
        else:
            self.send_json(404, {"error": "unsupported route"})

    def do_POST(self):
        if self.headers.get("Authorization") != f"Bearer {self.server.token}":
            self.send_json(401, {"error": "fixture token required"})
            return
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if not 0 < size <= 16 * 1024 * 1024:
                raise ValueError("invalid request size")
            body = json.loads(self.rfile.read(size))
            if self.path == "/v1/embeddings":
                inputs = body["input"]
                if not isinstance(inputs, list) or not all(isinstance(value, str) for value in inputs):
                    raise ValueError("invalid embedding request")
                self.server.note("embedding", len(inputs))
                data = [{"index": index, "embedding": self.server.replay.get(text) or vector(text, self.server.dimension)}
                        for index, text in enumerate(inputs)]
                self.send_json(200, {"object": "list", "model": body["model"], "data": data})
                return
            if self.path == "/v1/responses":
                message = next(item for item in reversed(body["input"]) if item.get("role") == "user")
                answer, kind, count = respond(json.loads(message["content"]))
                self.server.note(kind, count)
                content = json.dumps(answer, ensure_ascii=False)
                result = {"status": "completed", "output": [{"type": "message", "role": "assistant", "status": "completed",
                           "content": [{"type": "output_text", "text": content}]}]}
                if body.get("stream"):
                    events = [{"type": "response.output_text.delta", "delta": content},
                              {"type": "response.completed", "response": result}]
                    stream = "".join(f"data: {json.dumps(event, ensure_ascii=False)}\n\n" for event in events).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Content-Length", str(len(stream)))
                    self.end_headers()
                    self.wfile.write(stream)
                else:
                    self.send_json(200, result)
                return
            self.send_json(404, {"error": "unsupported route"})
        except (ValueError, TypeError, KeyError, StopIteration) as error:
            self.server.note("unsupported", 1)
            self.send_json(422, {"error": "fixture does not implement this request schema", "type": type(error).__name__})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=18765)
    parser.add_argument("--token", default="patentcompass-fixture")
    parser.add_argument("--dimension", type=int, default=1024)
    parser.add_argument("--replay-vectors", type=Path, help="JSON map of exact query strings to previously saved vectors")
    args = parser.parse_args()
    replay = json.loads(args.replay_vectors.read_text(encoding="utf-8")) if args.replay_vectors else {}
    if args.dimension < 1 or any(len(values) != args.dimension or not any(values) or
                                 not all(math.isfinite(value) for value in values) for values in replay.values()):
        parser.error("replay vectors must be finite nonzero vectors of --dimension")
    server = FixtureServer((args.host, args.port), args.token, args.dimension, replay)
    print(f"Fixture listening on {args.host}:{args.port}, dimension={args.dimension}, replay_queries={len(replay)}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
