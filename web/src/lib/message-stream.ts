export type StreamSegment = { stream_id: string; content: string; status: string; channel?: "answer" | "execution"; seq: number; start_seq?: number; message_id?: string };
export type StreamTool = { call_id: string; name: string; status: string; seq: number; start_seq: number; error_code?: string };
export type MessageStream = StreamSegment & { segments?: StreamSegment[]; tools?: StreamTool[] };
export const EMPTY_MESSAGE_STREAM: MessageStream = { stream_id: "", content: "", status: "reset", seq: 0 };
type StreamUpdate = { type: string; seq: number; payload: Partial<MessageStream> & { delta?: string; offset?: number; reason?: string; call_id?: string; name?: string; outcome?: string; error_code?: string } };

export function answerSegment(stream: MessageStream): StreamSegment | undefined {
  const candidates = stream.segments || (stream.stream_id ? [stream] : []);
  return [...candidates].reverse().find(segment => segment.channel === "answer" ||
    (!segment.channel && ["streaming", "completed", "failed", "cancelled"].includes(segment.status)));
}

function mergeSegment(previous: StreamSegment | undefined, next: StreamSegment): StreamSegment {
  if (previous?.channel && next.channel && previous.channel !== next.channel) return previous;
  return { ...next, channel: previous?.channel || next.channel };
}

export function updateMessageStream(current: MessageStream, update: StreamUpdate): MessageStream {
  const { type, seq, payload } = update;
  if (seq < current.seq) return current;
  if (seq === current.seq) return payload.stream_id === current.stream_id && ["failed", "cancelled"].includes(payload.status || "") ? { ...current, status: payload.status! } : current;
  const segments: StreamSegment[] = [...(current.segments || (current.stream_id ? [{ stream_id: current.stream_id, content: current.content, status: current.status, channel: current.channel, seq: current.seq, message_id: current.message_id }] : []))];
  const tools = [...(current.tools || [])];
  if (type.startsWith("agent.tool.")) {
    if (!payload.call_id || !payload.name) return current;
    const index = tools.findIndex(tool => tool.call_id === payload.call_id), previous = tools[index];
    const tool = { call_id: payload.call_id, name: payload.name, seq, start_seq: previous?.start_seq || seq,
      status: type === "agent.tool.completed" ? payload.outcome === "error" ? "failed" : "succeeded" : previous?.status || "running", error_code: payload.error_code };
    if (index < 0) tools.push(tool); else tools[index] = tool;
    return { ...current, seq, segments, tools };
  }
  if (!payload.stream_id) return current;
  if (type === "snapshot" && payload.segments) {
    for (const segment of payload.segments) {
      const index = segments.findIndex(item => item.stream_id === segment.stream_id);
      if (index < 0) segments.push(segment); else if (segment.seq >= segments[index].seq) segments[index] = mergeSegment(segments[index], segment);
    }
    for (const tool of payload.tools || []) {
      const index = tools.findIndex(item => item.call_id === tool.call_id);
      if (index < 0) tools.push(tool); else if (tool.seq >= tools[index].seq) tools[index] = tool;
    }
  } else {
    const index = segments.findIndex(item => item.stream_id === payload.stream_id), previous = segments[index];
    if (previous?.channel === "answer" && ["message.reset", "message.phase_completed"].includes(type)) return { ...current, seq };
    let content = previous?.content || "", status = payload.status || "streaming";
    if (type === "message.started") {
      if (previous) return { ...current, seq };
      for (let i = 0; i < segments.length; i++) if (segments[i].status === "streaming") segments[i] = { ...segments[i], status: "interrupted" };
    } else if (type === "message.delta") {
      if (previous && previous.status !== "streaming") return { ...current, seq };
      const length = Array.from(content).length, offset = payload.offset || 0;
      if (offset > length) return current;
      content += Array.from(payload.delta || "").slice(length - offset).join("");
    } else if (type === "message.reset") status = payload.reason === "validation_failed" ? "revised" : "phase_completed";
    else {
      content = payload.content ?? content;
      status = type === "message.phase_completed" ? "phase_completed" : payload.status || "completed";
    }
    const channel = payload.channel || (type === "message.completed" ? "answer" : ["message.reset", "message.phase_completed"].includes(type) ? "execution" : undefined);
    const segment = mergeSegment(previous, { stream_id: payload.stream_id, content, status, channel, seq, start_seq: previous?.start_seq || seq, message_id: payload.message_id || previous?.message_id });
    if (index < 0) segments.push(segment); else segments[index] = segment;
  }
  segments.sort((a, b) => (a.start_seq || a.seq) - (b.start_seq || b.seq));
  const latest = answerSegment({ ...current, segments }) || segments.at(-1);
  return latest ? { ...latest, seq, segments, tools } : { ...current, seq, segments, tools };
}
