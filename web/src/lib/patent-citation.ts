type Patent = {
  title?: string; applicants?: string[]; application_number?: string; number?: string;
  publication_number?: string; publication_date?: string; publication_numbers?: string[];
  publications?: { publication_number: string; publication_date: string }[];
};

export function patentCitation(row: Patent, index?: number) {
  const publication = row.publication_number ? row : row.publications?.filter(p => p.publication_number && p.publication_date)
    .sort((a,b) => a.publication_date.localeCompare(b.publication_date) || a.publication_number.localeCompare(b.publication_number))[0];
  const number = publication?.publication_number || row.publication_numbers?.[0] ||
    "公开号未载明（申请号 " + (row.application_number || row.number || "未载明") + "）";
  return (index ? "[" + index + "] " : "") + (row.applicants?.join("、") || "申请人未载明").trimEnd().replace(/\.+$/, "") +
    ". " + (row.title || "题名未载明") + ": " + number + "[P]. " + (publication?.publication_date || "公开日期未载明") + ".";
}
