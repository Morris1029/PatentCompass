"use client";
import { useState } from "react";
import { ErrorNotice, Modal } from "./shared";

export type AnswerVersions = {
  revision: number; message_id: string | null; can_reanswer: boolean;
  active_run_id: string | null; failed_run: { run_id: string; message: string } | null;
  versions: { message_id: string; reply_id: string; run_id: string }[];
};
export type AnswerEdit = { content: string; attachments: string[]; keep_reference: boolean };
const buttonClass = "text-button message-action";

export function AnswerActions({ content, versions, busy, reanswer, select }: {
  content: string; versions?: AnswerVersions; busy: boolean;
  reanswer: () => void; select: (messageId: string) => void;
}) {
  const [copy, setCopy] = useState("");
  const options = versions?.versions || [];
  const index = options.findIndex(item => item.message_id === versions?.message_id);
  return <div className="message-actions" role="group" aria-label="回答操作">
    <button type="button" className={buttonClass} onClick={async () => {
      try { await navigator.clipboard.writeText(content); setCopy("已复制"); }
      catch { setCopy("复制失败"); }
    }}>复制回复</button>
    <span className="small muted" role="status">{copy}</span>
    {versions?.can_reanswer && <button type="button" className={buttonClass} disabled={busy}
      onClick={reanswer}>重新回答</button>}
    {index >= 0 && options.length > 1 && <div className="answer-versions" role="group" aria-label="回答版本">
      <button type="button" className={buttonClass} aria-label="上一个回答版本" disabled={busy || index === 0}
        onClick={() => select(options[index - 1].message_id)}>‹</button>
      <span aria-live="polite">{index + 1} / {options.length}</span>
      <button type="button" className={buttonClass} aria-label="下一个回答版本" disabled={busy || index === options.length - 1}
        onClick={() => select(options[index + 1].message_id)}>›</button>
    </div>}
  </div>;
}

export function EditAnswerDialog({ content, attachments, hasReference, hasPatentEvidence, busy, error, close, submit }: {
  content: string; attachments: { id: string; name: string }[]; hasReference: boolean; hasPatentEvidence: boolean;
  busy: boolean; error: unknown; close: () => void; submit: (edit: AnswerEdit) => void;
}) {
  const [text, setText] = useState(content);
  const [keep, setKeep] = useState(attachments.map(item => item.id));
  const [keepReference, setKeepReference] = useState(true);
  const meaningful = !!text.trim() || keep.length > 0 || (keepReference && hasPatentEvidence);
  return <Modal title="改写并重发" close={() => { if (!busy) close(); }}>
    <form onSubmit={event => {
      event.preventDefault();
      if (!busy && meaningful) submit({ content: text, attachments: keep, keep_reference: keepReference });
    }}>
      <fieldset disabled={busy} className="answer-edit-fields">
        <label className="form-field">问题<textarea autoFocus value={text} rows={5} maxLength={40000}
          onChange={event => setText(event.target.value)} /></label>
        {attachments.map(attachment => <label className="radio-choice" key={attachment.id}>
          <input type="checkbox" checked={keep.includes(attachment.id)} onChange={event =>
            setKeep(ids => event.target.checked ? [...ids, attachment.id] : ids.filter(id => id !== attachment.id))} />
          保留 {attachment.name}
        </label>)}
        {hasReference && <label className="radio-choice">
          <input type="checkbox" checked={keepReference} onChange={event => setKeepReference(event.target.checked)} />
          保留本轮引用
        </label>}
      </fieldset>
      <p className="small muted">新回答将作为本轮的另一个版本。业务操作可通过输入框发起。</p>
      <ErrorNotice error={error} />
      <div className="actions">
        <button type="button" className="btn secondary" disabled={busy} onClick={close}>取消</button>
        <button type="submit" className="btn primary" disabled={busy || !meaningful}>保存并重发</button>
      </div>
    </form>
  </Modal>;
}
