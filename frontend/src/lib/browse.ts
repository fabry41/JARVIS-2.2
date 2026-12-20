import { apiRequest } from "@/lib/api";

export interface BrowseEntry {
  name: string;
  path: string;
  /** Percorso come lo vede il PC (con WORKSPACE_PATH_MAP); assente = uguale a `path`. */
  display?: string | null;
  kind: "dir" | "file";
  size: number;
  indexable: boolean;
}

export interface BrowseListing {
  path: string;
  display?: string | null;
  parent: string | null;
  is_root: boolean;
  entries: BrowseEntry[];
  truncated: boolean;
}

export const apiBrowse = (path: string) => apiRequest<BrowseListing>(`/knowledge/browse?path=${encodeURIComponent(path)}`);

/** «12 KB», «1,4 MB». */
export function formatSize(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toLocaleString("it-IT", { maximumFractionDigits: 1 })} MB`;
}

/** Briciole di pane di un percorso POSIX: [{label, path}] dalla radice all'ultima cartella. */
export function crumbs(path: string, rootPath: string): { label: string; path: string }[] {
  if (!path) return [];
  const out = [{ label: rootPath.split("/").filter(Boolean).pop() || rootPath, path: rootPath }];
  if (path === rootPath || !path.startsWith(rootPath)) return out;
  let acc = rootPath;
  for (const part of path.slice(rootPath.length).split("/").filter(Boolean)) {
    acc = `${acc.replace(/\/$/, "")}/${part}`;
    out.push({ label: part, path: acc });
  }
  return out;
}
