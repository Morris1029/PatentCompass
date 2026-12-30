"""Resumable real-model acceptance through the application's conversation API."""
import argparse
from datetime import datetime, timezone
import hashlib
from io import BytesIO
import json
from pathlib import Path
import time

from docx import Document
import httpx

from scope_setup import adopt_sample


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:3000")
    parser.add_argument("--output", default="storage/acceptance/intelligent-reports-20261115")
    parser.add_argument("--retry-failed", action="store_true")
    options = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    output = root / options.output
    output.mkdir(parents=True, exist_ok=True)
    path = output / "result.json"
    result = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {
        "started_at": datetime.now(timezone.utc).isoformat(), "real_model": True, "entry": "frontend conversation HTTP API", "phases": []}

    def save():
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")

    with httpx.Client(base_url=options.base_url, timeout=60, trust_env=False) as client:
        def request(method, url, body=None):
            key = hashlib.sha256(json.dumps([url, body], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            response = client.request(method, "/api" + url, json=body,
                headers={"Idempotency-Key": "intelligent-report-acceptance:" + key} if method != "GET" else {})
            response.raise_for_status()
            return response.json()

        def wait(run_id, phase):
            deadline, last = time.monotonic() + 1500, None
            while time.monotonic() < deadline:
                state = request("GET", f"/runs/{run_id}?view=progress")
                phase["state"] = state
                status = state["status"]
                progress = [(item.get("phase"), item.get("processed_count")) for item in state.get("activities", [])]
                marker = json.dumps([status, progress], sort_keys=True)
                if marker != last:
                    print(json.dumps({"phase": phase["name"], "run_id": run_id, "status": status}, ensure_ascii=False), flush=True)
                    last = marker
                save()
                if status in {"succeeded", "failed", "cancelled", "waiting_input"}:
                    return state
                time.sleep(2)
            phase["observation_timeout"] = True
            save()
            raise RuntimeError("Observation timed out; keep checking the saved live run_id instead of restarting it")

        try:
            if "project_id" not in result:
                datasets = request("GET", "/datasets?limit=200")
                versions = [version for dataset in datasets["items"] for version in dataset.get("versions", [])
                            if version["status"] == "ready" and 0 < version["quality"].get("application_count", 0) <= 8]
                version = min(versions, key=lambda item: item["quality"]["application_count"])
                project = request("POST", "/projects", {"name": "智能交互与自由报告验收 20261115",
                    "scope": {"industry": "无人机视觉自主降落", "goal": "技术证据、产业背景与验证布局路线", "coverage": "已导入验收样本，不能代表产业全集"}})
                result.update(project_id=project["id"], dataset_version_id=version["id"], application_count=version["quality"]["application_count"])
                save()
                project_path = f"/projects/{project['id']}"
                project = request("PUT", project_path + "/datasets", {"expected_revision": project["revision"], "dataset_version_ids": [version["id"]]})
                adopt_sample(request, project_path, project, version["id"])
            project = request("GET", "/projects/" + result["project_id"])
            if "image" not in result:
                image = request("POST", "/capabilities/generate_report_image/invoke", {"project_id": project["id"],
                    "prompt": "科研报告应用场景示意：视觉引导的小型无人机在停机平台自主降落，白色背景，专业工业设计插画，构图简洁，不要文字，不要数字，不含数据图。"})
                result["image"] = {"name": "image", "run_id": image["run_id"]}
                save()
            image = result["image"]
            if image.get("state", {}).get("status") == "failed" and options.retry_failed:
                image.setdefault("previous_failures", []).append(image["state"])
                retry = request("POST", f"/runs/{image['run_id']}/retry", {})
                image["run_id"] = retry["run_id"]; image.pop("state", None); save()
            if image.get("state", {}).get("status") not in {"succeeded", "failed", "cancelled"}:
                image["state"] = wait(image["run_id"], image)
            if image["state"]["status"] == "succeeded":
                artifact = image["state"]["result"]
                response = client.get(artifact["download_url"]); response.raise_for_status()
                (output / "illustration.png").write_bytes(response.content)
            image_note = (f"可在合适位置插入已生成的 AI 示意图，file_id={image['state']['result']['file_id']}。不要重复调用生图。"
                          if image["state"]["status"] == "succeeded" else "图像模型本地验收未成功，本报告先使用程序数据图和结构图，不重复生图。")
            phases = [
                ("chat", "简要解释什么是专利导航。只做普通问答，不分析数据，不生成报告。"),
                ("analysis", "基于已绑定样本完成统计分析，保存分析结果；不做全量语义分类，不生成报告。"),
                ("search", "请检索已导入专利中摄像头、视觉辅助自主降落的原文，自行扩展中英文同义词，引用实际申请号。只回答，不重新分析或生成报告。"),
                ("report", "请沿用已有统计分析，在本轮开启新的完整导航研究并生成报告。自由生成专业标题和大纲，至少覆盖研究方法、产业背景与趋势、专利样本态势、技术与主体分析、验证和布局路径五部分，每部分有实质论证和对应局限，不凑字数。产业背景需要联网检索并读取至少一个政府或机构官方原文，以真实段落引用节点关联来源；不能把样本当行业全集。插入至少一张冻结统计图，以及包含阶段行动、交付物和验收条件的程序路线结构图。由当前 Agent 分节撰写并发布可连续编辑的完整报告，不要只交付固定统计简报或大纲，不重新做全量语义分类。" + image_note),
                ("revision", "仅将刚生成的报告标题改为“无人机视觉降落专利导航报告（实际验收修订）”，保留正文、来源、统计和图形。"),
                ("export", "请把当前研究的最新报告导出为 Word，并返回真实下载链接。"),
            ]
            conversation = None
            for name, prompt in phases:
                phase = next((item for item in result["phases"] if item["name"] == name), None)
                if not phase:
                    body = {"content": prompt, "action": "auto", "semantic_mode": "off"}
                    sent = (request("POST", f"/conversations/{conversation}/messages", body) if conversation else
                            request("POST", f"/projects/{project['id']}/conversations", {"initial_message": body}))
                    phase = {"name": name, "run_id": sent["run_id"], "conversation_id": sent.get("conversation_id", conversation)}
                    result["phases"].append(phase); save()
                if phase.get("state", {}).get("status") == "failed" and options.retry_failed:
                    phase.setdefault("previous_failures", []).append(phase["state"])
                    retry = request("POST", f"/runs/{phase['run_id']}/retry", {})
                    phase["run_id"] = retry["run_id"]; phase.pop("state", None); save()
                state = phase.get("state")
                if not state or state["status"] != "succeeded":
                    state = wait(phase["run_id"], phase)
                if state["status"] != "succeeded":
                    raise RuntimeError(f"{name} ended in {state['status']}: {state.get('error') or state.get('input_request')}")
                conversation = state["result"]["conversation_id"]
                response = client.get(f"/api/runs/{phase['run_id']}/events")
                response.raise_for_status()
                events = {"items": [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]}
                (output / f"{name}-events.json").write_text(json.dumps(events, ensure_ascii=False, indent=2), encoding="utf-8")
                phase["confirmation_count"] = sum(item["event_type"] == "input.required" for item in events["items"])
                if phase["confirmation_count"]:
                    raise RuntimeError("A clear request unexpectedly asked for confirmation")
                if state["result"].get("report_version_id"):
                    report_id = state["result"].get("report_id") or request("GET", f"/projects/{project['id']}")["report_id"]
                    version = request("GET", f"/reports/{report_id}/versions/{state['result']['report_version_id']}")
                    (output / f"{name}-report.json").write_text(json.dumps(version, ensure_ascii=False, indent=2), encoding="utf-8")
                    if name == "report":
                        content = version["content"]
                        assert content["schema_version"] == 2
                        assert sum(block["type"] == "heading" for block in content["blocks"]) >= 5
                        assert any(block["type"] == "chart" for block in content["blocks"])
                        assert any(block["type"] == "diagram" for block in content["blocks"])
                        assert any(item["kind"] == "material" for item in content.get("source_references", []))
                if name == "export":
                    response = client.get(state["result"]["download_url"]); response.raise_for_status()
                    (output / "navigation-report.docx").write_bytes(response.content)
                    doc = Document(BytesIO(response.content))
                    assert doc.inline_shapes and any("实际验收修订" in p.text for p in doc.paragraphs)
                    result["export"] = {"bytes": len(response.content), "images": len(doc.inline_shapes), "tables": len(doc.tables)}
                phase["verified"] = True; save()
            result["status"] = "succeeded"; result.pop("error", None); save()
            print(json.dumps({"status": result["status"], "project_id": project["id"], "output": str(output)}, ensure_ascii=False), flush=True)
        except BaseException as error:
            result["status"], result["error"] = "incomplete", str(error); save()
            raise


if __name__ == "__main__":
    main()
