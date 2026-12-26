import { createContext, useContext, useId, useMemo, type ReactNode } from "react";
import { allocateProjectCovers, singleProjectCover, type CoverProject, type ProjectCover } from "@/lib/project-covers";

export function CompassMark({ size = 34 }: { size?: number }) {
  const id = useId();
  const compact = size <= 40;
  return <svg width={size} height={size} viewBox={compact ? "0 0 40 40" : "42 33 218 145"} fill="none" aria-hidden="true">
    <defs>
      <linearGradient id={`${id}-wing`} x1=".64" y1="0" x2=".42" y2="1">
        <stop stopColor="#00786e" /><stop offset=".4" stopColor="#0b9587" />
        <stop offset=".78" stopColor="#39b9a6" /><stop offset="1" stopColor="#73d7c4" />
      </linearGradient>
      <linearGradient id={`${id}-light`} x1="0" x2="1" y1="1" y2=".2">
        <stop stopColor="#a1e4d8" /><stop offset="1" stopColor="#ddf8ef" />
      </linearGradient>
      <linearGradient id={`${id}-fold`} x2=".85" y2="1">
        <stop stopColor="#79d9c3" /><stop offset="1" stopColor="#36b7a6" />
      </linearGradient>
      {!compact && <radialGradient id={`${id}-shadow`}>
        <stop stopColor="#0e524b" stopOpacity=".12" /><stop offset="1" stopColor="#0e524b" stopOpacity="0" />
      </radialGradient>}
    </defs>
    {compact ? <g stroke="#0b9587">
      <ellipse cx="20" cy="20" rx="20.3" ry="7.5" transform="rotate(-25 20 20)" strokeWidth="1.2" opacity=".54" />
      <ellipse cx="20" cy="21.9" rx="19.1" ry="6.8" transform="rotate(-14 20 21.9)" strokeWidth=".95" opacity=".32" />
    </g> : <>
      <ellipse cx="152" cy="157" rx="61" ry="18" fill={`url(#${id}-shadow)`} />
      <g stroke="#39b9a6" strokeWidth="1.9">
        <ellipse cx="151.3" cy="105" rx="95.1" ry="25.6" transform="rotate(-23.5 151.3 105)" opacity=".61" />
        <ellipse cx="152.2" cy="112.3" rx="87.3" ry="25.2" transform="rotate(-16.8 152.2 112.3)" opacity=".49" />
      </g>
    </>}
    <g transform={compact ? "translate(-26.4 -13.3) scale(.305)" : undefined}>
      <path fill={`url(#${id}-light)`} d="M105.5 114Q105.5 113.6 106.5 113.1L196 68 144.6 112.2 106.3 114.8Z" />
      <path fill={`url(#${id}-fold)`} d="M105.5 114 144.7 111.3 144 120.2 106.4 114.9Q105.5 114.8 105.5 114Z" />
      <path fill="#92e1d2" d="M143.5 119.9 144.6 111.3 159.4 150.4Q157.8 151.2 157.1 149.7Z" />
      <path fill={`url(#${id}-wing)`} d="M144.6 111.3 196 68 159.5 149.7Q158.7 151.6 157.9 149.5Z" />
      <path fill="#fff" opacity=".6" d="M190 73.1 144.2 111.1 144 115.2 144.9 111.7Z" />
    </g>
    <path fill={compact ? "#0b9587" : "#23ac9b"} transform={compact ? "translate(34.4 5.6) scale(.48)" : "translate(225.3 55.5)"}
      d="M0-8C.75-2 2-.75 8 0 2 .75.75 2 0 8-.75 2-2 .75-8 0-2-.75-.75-2 0-8Z" />
    {compact ? <circle cx="10.4" cy="10.5" r="1.28" fill="#39b9a6" /> : <>
      <path fill="#27b3a2" d="m114.4 77.3 2.7 2.7-2.7 2.7-2.7-2.7Z" />
      <circle cx="67" cy="117" r="1.5" fill="#7dd7c6" />
    </>}
  </svg>;
}

export function Wave() {
  return <svg className="wave" viewBox="0 0 562 155" fill="none" aria-hidden="true">
    <defs><linearGradient id="pc-wave-fade"><stop stopColor="#40cbb7" stopOpacity="0" /><stop offset=".3" stopColor="#6cd4bc" /><stop offset=".63" stopColor="#14a99a" /><stop offset=".85" stopColor="#70c6c2" /><stop offset="1" stopColor="#68d7c4" stopOpacity="0" /></linearGradient></defs>
    <g stroke="url(#pc-wave-fade)" strokeWidth=".78">{Array.from({ length: 35 }, (_, i) => {
      const t = i / 34;
      return <path key={i} d={`M0 ${91+t*20} C105 ${91-t*14} 131 ${24+t*147} 228 ${78+t*24} S345 ${-58+t*124} 439 ${63+t*36} Q493 ${129-51*t} 562 ${69-27*t}`} opacity={.82-t*.43} />;
    })}</g>
    <path stroke="#85bfb6" opacity=".68" strokeWidth=".85" strokeDasharray="2 4" d="M161 23v105M344 4v126M70 37h435M433 24v106" />
    {[[161,65],[344,37],[433,76]].map(([x,y]) => <g key={x}><circle cx={x} cy={y} r="7" stroke="#55bdab" strokeOpacity=".45" /><circle cx={x} cy={y} r="3.7" fill="#169f8e" stroke="white" /></g>)}
    <path d="M97 36h8m-4-4v8m154 61h8m-4-4v8m211-71h8m-4-4v8" stroke="#70bfb3" />
  </svg>;
}

const Covers = createContext<ReadonlyMap<string, ProjectCover>>(new Map());

export function ProjectCovers({ projects, children }: { projects: CoverProject[]; children: ReactNode }) {
  const covers = useMemo(() => allocateProjectCovers(projects), [projects]);
  return <Covers.Provider value={covers}>{children}</Covers.Provider>;
}

export function ProjectArt({ id, name }: { id: string; name: string }) {
  const { art, tone } = useContext(Covers).get(id) ?? singleProjectCover(id, name);
  return <div className={`project-art project-art-${art.theme} cover-${art.palette}`} aria-hidden="true"
    style={tone ? { filter: `hue-rotate(${tone}deg)` } : undefined}>
    <svg viewBox="0 0 320 128"><image href={`/illustrations/${art.theme}.svg`} width="320" height="128" /></svg>
  </div>;
}
