export type Applicant = {
  id: string; number: string; title: string; date: string; applicants: string[]; ipc: string[]; countries: string[];
  publication_number?: string; publication_date?: string;
  provinces?: string[] | null; cities?: string[] | null; offices?: string[] | null;
  topic?: string; labels?: Record<string, string[]>; status?: string; in_research?: boolean;
};
export type Theme = { id: string; label: string };
export type Group = { key: string; label: string; rows: Applicant[]; years: Map<string, number> };
export const dimensions = {
  topic: "来源主题", ipc: "IPC", methods: "技术方法", elements: "基础要素", scenarios: "应用场景",
  applicants: "申请人", countries: "申请人来源地",
  provinces: "省 / 州", cities: "城市 / 地区", offices: "公开局",
};
export type Dimension = keyof typeof dimensions;
export function reviewQueues(rows: Applicant[]) {
  const gaps: Applicant[] = [], candidates: Applicant[] = [];
  for (const row of rows) {
    if (row.status !== "review") continue;
    const complete = ["elements", "methods", "scenarios"].every(k => row.labels?.[k]?.length);
    (complete ? candidates : gaps).push(row);
  }
  return {gaps, candidates};
}
export function labelsFor(row: Applicant, dim: Dimension) {
  if (dim === "topic") return row.topic ? [row.topic] : [];
  if (dim === "ipc" || dim === "applicants" || dim === "countries") return row[dim];
  if (dim === "provinces" || dim === "cities" || dim === "offices") return row[dim] || [];
  return row.labels?.[dim] || [];
}

export function distribution(rows: Applicant[], dim: Dimension, taxonomy: Theme[]) {
  const labels = new Map(taxonomy.map(t => [t.id, t.label]));
  const groups = new Map<string, Group>();
  const totals = new Map<string, number>();
  for (const row of rows) {
    const year = row.date.slice(0, 4);
    totals.set(year, (totals.get(year) || 0) + 1);
    const keys = new Set(labelsFor(row, dim).filter(Boolean));
    if (!keys.size) keys.add(["methods", "elements", "scenarios"].includes(dim) ? (row.status ? "未归类" : "待分类") : "未提供");
    for (const key of keys) {
      let group = groups.get(key);
      if (!group) {
        group = { key, label: labels.get(key) || key, rows: [], years: new Map() };
        groups.set(key, group);
      }
      group.rows.push(row);
      group.years.set(year, (group.years.get(year) || 0) + 1);
    }
  }
  const missing = (key: string) => Number(["未归类", "待分类", "未提供"].includes(key));
  const list = Array.from(groups.values()).sort((a,b) =>
    missing(a.key) - missing(b.key) || b.rows.length - a.rows.length || a.label.localeCompare(b.label, "zh"));
  const years = Array.from(totals.keys()).sort();
  if (years.length && +years.at(-1)! - +years[0] <= 100) {
    for (let y = +years[0]; y <= +years.at(-1)!; y++) if (!totals.has(String(y))) years.push(String(y));
    years.sort();
  }
  return {list, groups, totals, years};
}

export function subset(rows: Applicant[], year: string) {
  return year ? rows.filter(row => row.date.startsWith(year)) : rows;
}

export function percent(n: number, total: number) {
  return total ? (100 * n / total).toFixed(1) + "%" : "无样本";
}
