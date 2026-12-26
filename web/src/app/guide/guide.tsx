"use client";

import { Fragment, useEffect, useLayoutEffect, useRef, useState } from "react";
import Link from "next/link";
import { ArrowLeft, ArrowRight, Check, ChevronDown, ChevronRight, Copy, Lightbulb, Menu, Search, X } from "lucide-react";
import { CompassMark } from "@/components/project-art";
import { chapters, searchGuide, tasks, type Chapter } from "./chapters";
import s from "./guide.module.css";

const chapterFor = (id: string) => chapters.find(chapter => chapter.id === id) || chapters[0];

function GuideSearch({ closeMenu }: { closeMenu: () => void }) {
  const input = useRef<HTMLInputElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const [value, setValue] = useState("");
  const [show, setShow] = useState(false);
  const [selected, setSelected] = useState(0);
  const results = searchGuide(value);
  const open = show && !!value.trim();
  useEffect(() => {
    const shortcut = (event: KeyboardEvent) => {
      if (event.key === "/" && !event.metaKey && !event.ctrlKey && document.activeElement !== input.current) {
        event.preventDefault();
        input.current?.focus();
      }
    };
    window.addEventListener("keydown", shortcut);
    return () => window.removeEventListener("keydown", shortcut);
  }, []);
  useEffect(() => {
    if (open) list.current?.children[selected]?.scrollIntoView({ block: "nearest", behavior: "instant" });
  }, [open, selected, value]);
  return <div className={s.search} onBlur={e => {
    if (!e.currentTarget.contains(e.relatedTarget)) setShow(false);
  }}>
    <label className={s.field}>
      <Search size={18} />
      <input id="find" ref={input} type="search" value={value} placeholder="搜索指南，如「导出 Word」"
        autoComplete="off" aria-label="搜索使用指南" aria-controls="matches" aria-expanded={open}
        role="combobox" aria-autocomplete="list" aria-activedescendant={open && results.length ? "match-" + selected : undefined}
        onChange={e => { setValue(e.target.value); setSelected(0); setShow(true); }}
        onFocus={() => { closeMenu(); setShow(true); }} onClick={() => setShow(true)}
        onKeyDown={e => {
          if (e.nativeEvent.isComposing || !open) return;
          if (e.key === "Escape") { e.preventDefault(); setShow(false); }
          if (!results.length) return;
          if (e.key === "ArrowDown" || e.key === "ArrowUp") {
            e.preventDefault();
            setSelected((selected + (e.key === "ArrowDown" ? 1 : -1) + results.length) % results.length);
          }
          if (e.key === "Enter") { e.preventDefault(); list.current?.querySelector<HTMLAnchorElement>("[aria-selected=true]")?.click(); }
        }} />
      <kbd>/</kbd>
    </label>
    {open && <div id="matches" ref={list} className={s.matches} role="listbox" aria-label="搜索结果">
      {results.map(({ chapter, href, text }, i) =>
        <a key={chapter.id} href={href} id={"match-" + i} role="option" tabIndex={-1} aria-selected={i === selected}
          onClick={() => { input.current?.blur(); setShow(false); setValue(""); setSelected(0); }}>
          <chapter.icon size={18} /><span><strong>{chapter.label}</strong><small>{text}</small></span>
        </a>)}
      {!results.length && <p>没有找到相关说明。试试「检索」「报告」或「数据」。</p>}
    </div>}
  </div>;
}

function Example({ chapter }: { chapter: Chapter }) {
  const text = useRef<HTMLParagraphElement>(null);
  const [status, setStatus] = useState("复制");
  useEffect(() => {
    if (status === "复制") return;
    const timer = setTimeout(() => setStatus("复制"), 1900);
    return () => clearTimeout(timer);
  }, [status]);
  async function copy() {
    try {
      await navigator.clipboard.writeText(chapter.prompt!);
      setStatus("已复制");
    } catch {
      if (text.current) window.getSelection()?.selectAllChildren(text.current);
      setStatus("请手动复制");
    }
  }
  return <section id="example" className={s.example}>
    <h2><Lightbulb size={18} />{chapter.prompt ? "试试这样问" : "使用提示"}
      {chapter.prompt && <button id="copy" className={s.copy} onClick={copy} aria-live="polite">
        {status === "已复制" ? <Check size={15} /> : <Copy size={15} />}{status}
      </button>}
    </h2>
    <p ref={text}>{chapter.prompt || chapter.note}</p>
  </section>;
}

function Article({ chapter }: { chapter: Chapter }) {
  const first = chapter === chapters[0];
  const index = chapters.indexOf(chapter);
  const previous = chapters[index - 1], next = chapters[index + 1] || chapters[0];
  return <>
    <div className={first ? s.hero + " " + s.start : s.hero} id="top">
      {chapter.path && <div className={s.crumb}><chapter.icon size={17} />
        {chapter.path.split(" / ").map((label, i) => <Fragment key={label}>{!!i && <b>/</b>}{label}</Fragment>)}
      </div>}
      <h1>{chapter.label}</h1><p>{chapter.intro}</p>
      {first && <img alt="" src="/illustrations/flight.svg" />}
    </div>
    <section id="steps">
      <h2>{first ? "三步完成第一次研究" : "操作步骤"}</h2>
      <ol className={s.steps}>{chapter.steps.map(([title, body, link], i) =>
        <li key={title}><span>{i + 1}</span><div><h3>{title}</h3><p>{body}
          {link && <a className={s.link} href={"#" + link}>{chapterFor(link).label}<ArrowRight size={15} /></a>}
        </p></div></li>)}</ol>
    </section>
    {first ? <section id="tasks">
      <h2>按任务查找</h2>
      <div className={s.tasks}>{tasks.map(([task, id]) =>
        <a href={"#" + id} key={id}>{task}<span>{chapterFor(id).label}</span><ChevronRight size={16} /></a>)}</div>
    </section> : <Example chapter={chapter} />}
    <section id="faq">
      <h2>常见问题</h2>
      {chapter.faq.map(([question, answer]) =>
        <details key={question}><summary>{question}<ChevronDown size={17} /></summary><p>{answer}</p></details>)}
    </section>
    <nav className={s.next} aria-label="翻页">
      {previous && <a href={"#" + previous.id} rel="prev"><small>上一篇</small><span><ArrowLeft size={16} />{previous.label}</span></a>}
      <a href={"#" + next.id} rel="next"><small>下一篇</small><span>{next.label}<ArrowRight size={16} /></span></a>
    </nav>
  </>;
}

export default function Guide() {
  const [route, setRoute] = useState<string[]>([]);
  const [id, section, question] = route;
  const chapter = chapterFor(id);
  const [menu, setMenu] = useState(false);
  const [current, setCurrent] = useState("top");
  const menuButton = useRef<HTMLButtonElement>(null);
  const modules = useRef<HTMLElement>(null);
  const main = useRef<HTMLElement>(null);
  const first = chapter === chapters[0];
  const outline = [
    ["top", chapter.label], ["steps", first ? "三步完成研究" : "操作步骤"],
    first ? ["tasks", "按任务查找"] : ["example", chapter.prompt ? "试试这样问" : "使用提示"],
    ["faq", "常见问题"]
  ];

  useEffect(() => {
    const navigate = () => {
      setMenu(false);
      setRoute(location.hash.slice(1).split("/"));
    };
    navigate();
    window.addEventListener("hashchange", navigate);
    return () => window.removeEventListener("hashchange", navigate);
  }, []);

  useLayoutEffect(() => {
    const directory = modules.current!;
    const link = directory.querySelector<HTMLAnchorElement>("[aria-current=page]")!;
    if (link.offsetTop < directory.scrollTop + 8 || link.offsetTop + link.offsetHeight > directory.scrollTop + directory.clientHeight - 10) {
      directory.scrollTop = link.offsetTop - directory.clientHeight / 2;
    }
    if (menu) link.focus({ preventScroll: true });
  }, [chapter, menu]);

  useLayoutEffect(() => {
    const page = main.current!;
    if (!route.length) return;
    document.title = chapter.label + " · 专利导航使用指南";
    const items = Array.from(page.querySelectorAll<HTMLElement>("section"));
    const target = items.find(item => item.id === section);
    if (target) {
      if (section === "faq") {
        const entries = target.querySelectorAll("details");
        (entries[Number(question)] || entries[0]).open = true;
      }
      target.scrollIntoView({ behavior: "instant" });
    } else window.scrollTo({ top: 0, behavior: "instant" });
    if (document.activeElement?.id !== "find") page.focus({ preventScroll: true });
    const highlight = () => {
      const last = window.scrollY > 0 && document.documentElement.scrollHeight - window.innerHeight - window.scrollY < 2;
      let active = "top";
      for (const item of items) if (last || item.getBoundingClientRect().top <= 120) active = item.id;
      if (target && (last || !window.scrollY) && target.getBoundingClientRect().top >= 70) active = target.id;
      setCurrent(active);
    };
    highlight();
    window.addEventListener("scroll", highlight, { passive: true });
    return () => window.removeEventListener("scroll", highlight);
  }, [chapter, section, question, route]);

  return <div className={s.guide} onClick={e => {
    const link = (e.target as Element).closest("a");
    if (link?.hash && link.hash === location.hash && !e.metaKey && !e.ctrlKey) {
      e.preventDefault();
      setMenu(false);
      setRoute(link.hash.slice(1).split("/"));
    }
  }} onKeyDown={e => {
    if (e.key === "Escape" && menu) { setMenu(false); menuButton.current?.focus(); }
  }}>
    <header className={s.top}>
      <div className={s.bar}>
        <button id="menu" ref={menuButton} className={s.menu} aria-label={menu ? "关闭模块目录" : "打开模块目录"}
          aria-expanded={menu} aria-controls="modules" onClick={() => setMenu(!menu)}>
          {menu ? <X size={20} /> : <Menu size={20} />}
        </button>
        <a href="#start" className={s.brand}><CompassMark />专利导航<span>使用指南</span></a>
        <GuideSearch closeMenu={() => setMenu(false)} />
        <Link href="/" className={s.back}><ArrowLeft size={18} />返回工作台</Link>
      </div>
    </header>
    <div className={s.manual}>
      {menu && <div className={s.shade} onClick={() => setMenu(false)} />}
      <nav id="modules" ref={modules} className={menu ? s.modules + " " + s.open : s.modules} aria-label="模块目录">
        {chapters.map(c => <Fragment key={c.id}>
          {c.group && <h2>{c.group}</h2>}
          <a href={"#" + c.id} aria-current={chapter === c ? "page" : undefined}><c.icon size={17} />{c.label}</a>
        </Fragment>)}
      </nav>
      <main id="page" ref={main} className={s.page} tabIndex={-1}><Article key={chapter.id} chapter={chapter} /></main>
      <aside aria-label="本页内容"><strong>本页内容</strong>
        <nav id="outline" className={s.outline}>{outline.map(([key, title]) =>
          <a key={key} data-target={key} href={"#" + chapter.id + "/" + key} aria-current={current === key ? "location" : undefined}>{title}</a>)}</nav>
      </aside>
    </div>
  </div>;
}
