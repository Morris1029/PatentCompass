"use client";
import { useState } from "react";
import { ErrorNotice, Modal } from "./shared";
import type { Navigate } from "./workspace";

export type ConversationNotice = {
  id: string; run_id: string; conversation_id: string; conversation_title: string;
  project_id: string; project_name: string; message_id: string | null; created_at: string;
  status: "succeeded" | "failed" | "waiting_input";
};
export type ConversationNoticeFeed = {
  items: ConversationNotice[]; observed_at: string; running_conversation_ids: string[];
};
const labels = { succeeded: "回复已完成", failed: "执行失败", waiting_input: "待确认" };

export default function ConversationNotifications({ items, unread, error, loading, close, navigate, markRead }: {
  items: ConversationNotice[]; unread: Set<string>; error: unknown; loading: boolean;
  close: () => void; navigate: Navigate; markRead: (ids: string[]) => void;
}) {
  const [unreadOnly, setUnreadOnly] = useState(false);
  const visible = unreadOnly ? items.filter(item => unread.has(item.id)) : items;
  return <Modal title="对话通知" close={close}>
    <ErrorNotice error={error} />
    <div className="notice-filter" role="group" aria-label="通知筛选">
      <button type="button" aria-pressed={!unreadOnly} onClick={() => setUnreadOnly(false)}>全部</button>
      <button type="button" aria-pressed={unreadOnly} onClick={() => setUnreadOnly(true)}>未读 {unread.size}</button>
    </div>
    {!visible.length && !error && <p role="status">{loading ? "正在读取通知…" : unreadOnly ? "没有未读通知" : "暂无对话通知"}</p>}
    <ul className="conversation-notice-list">{visible.map(item => <li key={item.id}>
      <button type="button" className="conversation-notice" data-status={item.status} onClick={() => {
        markRead([item.id]);
        close();
        navigate({ project: item.project_id, view: "chat", conversation: item.conversation_id,
          research: null, message: item.message_id, version: null, diff: null, anchor: null });
      }}>
        <span className="conversation-notice-title">
          {unread.has(item.id) && <span className="conversation-unread" aria-label="未读" role="img" />}
          <strong>{labels[item.status]}</strong>
          <time dateTime={item.created_at}>{new Date(item.created_at).toLocaleString("zh-CN", {
            month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit",
          })}</time>
        </span>
        <span className="notice-project">{item.project_name}</span>
        <span className="notice-conversation" title={item.conversation_title}>{item.conversation_title}</span>
      </button>
    </li>)}</ul>
  </Modal>;
}
