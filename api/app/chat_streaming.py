"""Persist public answer deltas independently of completed conversation messages."""
from sqlalchemy import select

from app.models import RunEvent, new_id


def stream_response(ctx, turn, messages, tools=None, *, show_deltas=True, channel=None):
    from app import model_provider
    stream_id = f"{ctx.run_id}:{turn}:{new_id()}"
    identity = {"stream_id": stream_id, **({"channel": channel} if channel else {})}
    if show_deltas:
        ctx.emit("message.started", identity)
    offset = 0
    parts = []

    def publish(text):
        nonlocal offset
        if not text:
            return
        parts.append(text)
        ctx.emit("message.delta", {**identity, "offset": offset, "delta": text})
        offset += len(text)

    response = model_provider.measured(ctx, channel or "execution",
        lambda: model_provider.stream_chat(messages, tools=tools, on_delta=publish if show_deltas else None))
    if response.get("tool_calls") and channel != "answer":
        ctx.emit("message.phase_completed", {"stream_id": stream_id, "content": response.get("content") or "".join(parts)})
    return {**response, "_stream_id": stream_id}


def stream_for_run(session, run):
    events = session.scalars(select(RunEvent).where(RunEvent.run_id == run.id, RunEvent.event_type.in_(
        ["message.started", "message.delta", "message.reset", "message.phase_completed", "message.completed",
         "agent.tool.called", "agent.tool.completed"])).order_by(RunEvent.seq)).all()
    segments, tools = {}, {}
    for event in events:
        payload = event.payload
        if event.event_type.startswith("agent.tool."):
            key = payload.get("call_id")
            if key:
                previous = tools.get(key, {})
                tools[key] = {**previous, **payload, "seq": event.seq, "start_seq": previous.get("start_seq", event.seq),
                    "status": ("failed" if payload.get("outcome") == "error" else "succeeded")
                    if event.event_type == "agent.tool.completed" else previous.get("status", "running")}
            continue
        stream_id = payload.get("stream_id")
        if not stream_id:
            continue
        if event.event_type == "message.started":
            for previous in segments.values():
                if previous["status"] == "streaming":
                    previous["status"] = "interrupted"
            segments[stream_id] = {"stream_id": stream_id, "content": "", "status": "streaming", "channel": payload.get("channel"),
                                   "offset": 0, "seq": event.seq, "start_seq": event.seq}
        elif event.event_type in {"message.completed", "message.phase_completed"}:
            if event.event_type == "message.phase_completed" and segments.get(stream_id, {}).get("channel") == "answer":
                continue
            content = payload["content"]
            segments[stream_id] = {**segments.get(stream_id, {"start_seq": event.seq}), "stream_id": stream_id,
                "content": content, "channel": "answer" if event.event_type == "message.completed" else "execution",
                "status": "completed" if event.event_type == "message.completed" else "phase_completed",
                "offset": len(content), "seq": event.seq, **({"message_id": payload["message_id"]} if payload.get("message_id") else {})}
        elif stream_id in segments:
            stream = segments[stream_id]
            if event.event_type == "message.reset":
                if stream.get("channel") != "answer":
                    stream.update(channel="execution", status="revised" if payload.get("reason") == "validation_failed" else "phase_completed", seq=event.seq)
            elif stream["status"] == "streaming":
                if payload["offset"] == stream["offset"]:
                    stream["content"] += payload["delta"]
                    stream["offset"] = len(stream["content"])
                stream["seq"] = event.seq
    if not segments and not tools:
        return None
    answers = [segment for segment in segments.values() if segment.get("channel") == "answer"]
    stream = answers[-1] if answers else next(reversed(segments.values())) if segments else {
        "stream_id": run.id + ":execution", "content": "", "channel": "execution", "status": "executing", "seq": events[-1].seq}
    if stream["status"] == "streaming" and run.status in {"failed", "cancelled"}:
        stream["status"] = run.status
    return {**stream, "seq": events[-1].seq, "segments": list(segments.values()), "tools": list(tools.values())}
