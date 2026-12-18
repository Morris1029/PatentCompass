import test from "node:test";
import assert from "node:assert/strict";
import { answerSegment, EMPTY_MESSAGE_STREAM, updateMessageStream } from "../src/lib/message-stream.ts";
import { reportOrderChanged, sameReportValue } from "../src/lib/report-diff.ts";

test("stream handles emoji offsets, repeated frames and newer snapshots without duplicating text", () => {
  let state = updateMessageStream(EMPTY_MESSAGE_STREAM, { type: "message.started", seq: 1, payload: { stream_id: "a" } });
  state = updateMessageStream(state, { type: "message.delta", seq: 2, payload: { stream_id: "a", offset: 0, delta: "你好🧭" } });
  state = updateMessageStream(state, { type: "message.delta", seq: 3, payload: { stream_id: "a", offset: 3, delta: "，继续" } });
  state = updateMessageStream(state, { type: "message.delta", seq: 3, payload: { stream_id: "a", offset: 3, delta: "，继续" } });
  assert.equal(state.content, "你好🧭，继续");
  state = updateMessageStream(state, { type: "snapshot", seq: 4, payload: { stream_id: "a", content: "你好🧭，继续回答", status: "streaming" } });
  const newer = state;
  state = updateMessageStream(state, { type: "snapshot", seq: 2, payload: { stream_id: "a", content: "你好🧭", status: "streaming" } });
  assert.deepEqual(state, newer);
});

test("tool phases remain readable and a completed response remains recoverable after reconnect", () => {
  let state = updateMessageStream(EMPTY_MESSAGE_STREAM, { type: "snapshot", seq: 3, payload: { stream_id: "candidate", content: "先看看", status: "streaming" } });
  state = updateMessageStream(state, { type: "message.reset", seq: 4, payload: { stream_id: "candidate" } });
  assert.equal(state.segments[0].content, "先看看");
  state = updateMessageStream(state, { type: "message.completed", seq: 8, payload: { stream_id: "answer", content: "**完整回答**", message_id: "message" } });
  assert.equal(state.content, "**完整回答**");
  assert.equal(state.status, "completed");
  assert.equal(state.message_id, "message");
  assert.equal(state.segments[0].content, "先看看");
  assert.equal(updateMessageStream(state, { type: "snapshot", seq: 8, payload: { stream_id: "answer", status: "failed" } }).status, "failed");
});

test("new rounds and reconnect snapshots retain previous phases without replaying the answer", () => {
  let state = updateMessageStream(EMPTY_MESSAGE_STREAM, { type: "message.started", seq: 1, payload: { stream_id: "phase" } });
  state = updateMessageStream(state, { type: "message.delta", seq: 2, payload: { stream_id: "phase", offset: 0, delta: "先核对证据" } });
  state = updateMessageStream(state, { type: "message.phase_completed", seq: 3, payload: { stream_id: "phase", content: "先核对证据" } });
  state = updateMessageStream(state, { type: "message.started", seq: 4, payload: { stream_id: "answer" } });
  state = updateMessageStream(state, { type: "message.delta", seq: 5, payload: { stream_id: "answer", offset: 0, delta: "完整结果🧭" } });
  state = updateMessageStream(state, { type: "snapshot", seq: 4, payload: { stream_id: "answer", content: "完", status: "streaming" } });
  assert.equal(state.content, "完整结果🧭");
  assert.equal(state.segments[0].content, "先核对证据");
  state = updateMessageStream(state, { type: "message.completed", seq: 6, payload: { stream_id: "answer", content: "完整结果🧭", message_id: "saved" } });
  assert.equal(state.segments.length, 2);
  assert.equal(state.content, "完整结果🧭");
});

test("a missing delta waits for the durable snapshot instead of appending a broken fragment", () => {
  assert.deepEqual(updateMessageStream(EMPTY_MESSAGE_STREAM, { type: "message.delta", seq: 4, payload: { stream_id: "a", offset: 20, delta: "尾段" } }), EMPTY_MESSAGE_STREAM);
});

test("formal answer channel cannot be moved into execution by later phase events or snapshots", () => {
  let state = updateMessageStream(EMPTY_MESSAGE_STREAM, { type: "message.started", seq: 1, payload: { stream_id: "answer", channel: "answer" } });
  state = updateMessageStream(state, { type: "message.delta", seq: 2, payload: { stream_id: "answer", channel: "answer", offset: 0, delta: "正式回答🧭" } });
  state = updateMessageStream(state, { type: "message.phase_completed", seq: 3, payload: { stream_id: "answer", content: "不能搬走" } });
  state = updateMessageStream(state, { type: "message.reset", seq: 4, payload: { stream_id: "answer", reason: "validation_failed" } });
  state = updateMessageStream(state, { type: "snapshot", seq: 5, payload: { stream_id: "answer", segments: [{ stream_id: "answer", channel: "execution", content: "错误归类", status: "phase_completed", seq: 5 }] } });
  assert.equal(answerSegment(state).content, "正式回答🧭");
  assert.equal(answerSegment(state).channel, "answer");
});

test("execution receipts remain separate while final answers and partial failures survive snapshots", () => {
  let state = updateMessageStream(EMPTY_MESSAGE_STREAM, { type: "agent.tool.called", seq: 1, payload: { call_id: "tool", name: "search_patents" } });
  assert.equal(answerSegment(state), undefined);
  state = updateMessageStream(state, { type: "message.started", seq: 2, payload: { stream_id: "answer", channel: "answer" } });
  state = updateMessageStream(state, { type: "message.delta", seq: 3, payload: { stream_id: "answer", offset: 0, delta: "保留的正文" } });
  state = updateMessageStream(state, { type: "snapshot", seq: 4, payload: { stream_id: "answer", segments: [{ stream_id: "answer", channel: "answer", content: "保留的正文", status: "failed", seq: 4 }] } });
  state = updateMessageStream(state, { type: "agent.tool.completed", seq: 5, payload: { call_id: "tool", name: "search_patents", outcome: "returned" } });
  assert.equal(answerSegment(state).content, "保留的正文");
  assert.equal(answerSegment(state).status, "failed");
  assert.equal(state.tools[0].status, "succeeded");
});

test("report comparisons ignore object key order and insertion positions, but detect relative moves", () => {
  assert.equal(sameReportValue({ text: "内容", layout: { width: 50, align: "left" } }, { layout: { align: "left", width: 50 }, text: "内容" }), true);
  assert.equal(reportOrderChanged([{ id: "a" }, { id: "b" }], [{ id: "new" }, { id: "a" }, { id: "b" }]), false);
  assert.equal(reportOrderChanged([{ id: "a" }, { id: "b" }], [{ id: "b" }, { id: "a" }]), true);
});
