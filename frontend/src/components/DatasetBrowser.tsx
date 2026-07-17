import { useMemo, useState } from "react";
import type { DatasetSummary } from "../types";
import { Icon } from "./Icon";

interface FolderNode {
  name: string;
  path: string;
  children: FolderNode[];
  datasets: DatasetSummary[];
}

function buildTree(datasets: DatasetSummary[]): FolderNode {
  const root: FolderNode = { name: "", path: "", children: [], datasets: [] };
  const childMaps = new WeakMap<FolderNode, Map<string, FolderNode>>();
  childMaps.set(root, new Map());

  for (const dataset of datasets) {
    const parts = dataset.relativePath.split(/[\\/]/).filter((part) => part && part !== ".");
    const folders = parts.slice(0, Math.max(0, parts.length - 1));
    let node = root;
    for (const folder of folders) {
      const map = childMaps.get(node) ?? new Map<string, FolderNode>();
      childMaps.set(node, map);
      let child = map.get(folder);
      if (!child) {
        child = {
          name: folder,
          path: [node.path, folder].filter(Boolean).join("/"),
          children: [],
          datasets: [],
        };
        map.set(folder, child);
        node.children.push(child);
        childMaps.set(child, new Map());
      }
      node = child;
    }
    node.datasets.push(dataset);
  }

  const sort = (node: FolderNode) => {
    node.children.sort((a, b) => a.name.localeCompare(b.name));
    node.datasets.sort((a, b) => a.name.localeCompare(b.name));
    node.children.forEach(sort);
  };
  sort(root);
  return root;
}

function DatasetButton({
  dataset,
  selected,
  onSelect,
}: {
  dataset: DatasetSummary;
  selected: boolean;
  onSelect: () => void;
}) {
  return (
    <button
      type="button"
      className={`dataset-item ${selected ? "selected" : ""}`}
      onClick={onSelect}
      title={dataset.relativePath}
    >
      <span className={`dataset-dot ${dataset.status}`} />
      <span className="dataset-item-copy">
        <span className="dataset-item-name">{dataset.name}</span>
        <span className="dataset-item-meta">
          {dataset.version} · {dataset.episodeCount.toLocaleString()} eps
        </span>
      </span>
    </button>
  );
}

function Folder({
  node,
  selectedId,
  onSelect,
  depth = 0,
}: {
  node: FolderNode;
  selectedId: string | null;
  onSelect: (dataset: DatasetSummary) => void;
  depth?: number;
}) {
  const [open, setOpen] = useState(true);
  return (
    <div className="folder-node">
      <button
        type="button"
        className="folder-row"
        style={{ paddingLeft: 10 + depth * 12 }}
        onClick={() => setOpen((value) => !value)}
        aria-expanded={open}
      >
        <Icon name={open ? "chevron-down" : "chevron-right"} />
        <Icon name="folder" />
        <span>{node.name}</span>
      </button>
      {open && (
        <div>
          {node.children.map((child) => (
            <Folder
              key={child.path}
              node={child}
              selectedId={selectedId}
              onSelect={onSelect}
              depth={depth + 1}
            />
          ))}
          <div style={{ paddingLeft: depth * 12 }}>
            {node.datasets.map((dataset) => (
              <DatasetButton
                key={dataset.id}
                dataset={dataset}
                selected={dataset.id === selectedId}
                onSelect={() => onSelect(dataset)}
              />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

export function DatasetBrowser({
  rootName,
  datasets,
  selectedId,
  loading,
  rescanning,
  error,
  onSelect,
  onRescan,
}: {
  rootName: string;
  datasets: DatasetSummary[];
  selectedId: string | null;
  loading: boolean;
  rescanning: boolean;
  error?: string;
  onSelect: (dataset: DatasetSummary) => void;
  onRescan: () => void;
}) {
  const [query, setQuery] = useState("");
  const filtered = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase();
    if (!needle) return datasets;
    return datasets.filter((dataset) =>
      `${dataset.name} ${dataset.relativePath} ${dataset.version}`.toLocaleLowerCase().includes(needle),
    );
  }, [datasets, query]);
  const tree = useMemo(() => buildTree(filtered), [filtered]);

  return (
    <aside className="dataset-browser" aria-label="Datasets">
      <div className="sidebar-heading">
        <div>
          <p className="eyebrow">Workspace</p>
          <h2 title={rootName}>{rootName}</h2>
        </div>
        <button
          className="icon-button"
          type="button"
          onClick={onRescan}
          disabled={rescanning}
          title="Rescan dataset folders"
          aria-label="Rescan dataset folders"
        >
          <Icon name="refresh" className={rescanning ? "spin" : ""} />
        </button>
      </div>
      <label className="search-field">
        <Icon name="search" />
        <input
          type="search"
          value={query}
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Find a dataset"
          aria-label="Find a dataset"
        />
        {query && (
          <button type="button" onClick={() => setQuery("")} aria-label="Clear search">
            <Icon name="x" />
          </button>
        )}
      </label>
      <div className="dataset-tree">
        {loading ? (
          <div className="sidebar-message"><span className="loader" />Discovering datasets…</div>
        ) : error ? (
          <div className="sidebar-error"><Icon name="warning" />{error}</div>
        ) : filtered.length === 0 ? (
          <div className="sidebar-message">No matching datasets</div>
        ) : (
          <>
            {tree.children.map((folder) => (
              <Folder
                key={folder.path}
                node={folder}
                selectedId={selectedId}
                onSelect={onSelect}
              />
            ))}
            {tree.datasets.map((dataset) => (
              <DatasetButton
                key={dataset.id}
                dataset={dataset}
                selected={dataset.id === selectedId}
                onSelect={() => onSelect(dataset)}
              />
            ))}
          </>
        )}
      </div>
      <div className="sidebar-footer">
        <span className="read-only-pill"><span /> Read only</span>
        <span>{datasets.length} datasets</span>
      </div>
    </aside>
  );
}
