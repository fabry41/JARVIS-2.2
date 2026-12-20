"use client";

import "@xyflow/react/dist/style.css";
import React, { useEffect, useMemo, useState } from "react";
import {
  Background, BaseEdge, Controls, Handle, MiniMap, Position, ReactFlow, useInternalNode,
  type Edge, type EdgeProps, type Node, type NodeProps,
} from "@xyflow/react";
import { Loader2 } from "lucide-react";
import { Select } from "@/components/ui/primitives";
import { useKnowledgeStore } from "@/store/knowledge";
import {
  connectionsOf, forceLayout, nodeBox, rectBorderPoint, sourceOptionLabel, typeColor, type KgNode,
} from "@/lib/knowledge";

interface PillData extends Record<string, unknown> {
  label: string;
  type: string;
  font: number;
  w: number;
  mentions: number;
  dim: boolean;
  chosen: boolean;
}

/** Nodo «a pillola»: il nome è sempre per intero (va a capo); più è grande il testo, più la voce è citata. */
function PillNode({ data }: NodeProps<Node<PillData>>) {
  const color = typeColor(data.type);
  const hidden = { opacity: 0, pointerEvents: "none" as const, left: "50%", top: "50%", width: 1, height: 1, minWidth: 0, minHeight: 0 };
  return (
    <div
      title={`${data.label} · citata ${data.mentions} ${data.mentions === 1 ? "volta" : "volte"}`}
      style={{
        width: data.w, fontSize: data.font, lineHeight: 1.25, textAlign: "center", padding: "6px 10px", borderRadius: 999,
        color: "#f4f4f5", background: `${color}26`, border: `${data.chosen ? 3 : 1.5}px solid ${color}`,
        opacity: data.dim ? 0.22 : 1, wordBreak: "break-word", transition: "opacity 150ms",
        boxShadow: data.chosen ? `0 0 0 4px ${color}33` : undefined,
      }}
    >
      {data.label}
      <Handle type="target" position={Position.Top} style={hidden} isConnectable={false} />
      <Handle type="source" position={Position.Top} style={hidden} isConnectable={false} />
    </div>
  );
}

interface LinkData extends Record<string, unknown> {
  weight: number;
  active: boolean;
  dim: boolean;
}

/** Arco «flottante»: va da bordo a bordo lungo la retta fra i centri, mai verso punti di attacco casuali. */
function FloatingEdge({ id, source, target, label, data }: EdgeProps<Edge<LinkData>>) {
  const from = useInternalNode(source);
  const to = useInternalNode(target);
  if (!from || !to) return null;
  const box = (n: NonNullable<typeof from>) => ({ w: n.measured.width ?? 0, h: n.measured.height ?? 0 });
  const center = (n: NonNullable<typeof from>) => ({ x: n.internals.positionAbsolute.x + (n.measured.width ?? 0) / 2, y: n.internals.positionAbsolute.y + (n.measured.height ?? 0) / 2 });
  const a = center(from);
  const b = center(to);
  const start = rectBorderPoint(a, box(from), b);
  const end = rectBorderPoint(b, box(to), a);
  const active = !!data?.active;
  return (
    <BaseEdge
      id={id}
      path={`M ${start.x},${start.y} L ${end.x},${end.y}`}
      label={active ? label : undefined}
      labelX={(start.x + end.x) / 2}
      labelY={(start.y + end.y) / 2}
      labelStyle={{ fill: "#e4e4e7", fontSize: 11 }}
      labelBgStyle={{ fill: "#0e0e11" }}
      labelBgPadding={[4, 2]}
      style={{
        stroke: active ? "#818cf8" : "#6366f1", strokeWidth: active ? 2.5 : Math.min(3, 0.8 + (data?.weight ?? 1) * 0.4),
        opacity: data?.dim ? 0.06 : active ? 1 : 0.35,
      }}
    />
  );
}

const nodeTypes = { pill: PillNode };
const edgeTypes = { floating: FloatingEdge };

/** Grafo della conoscenza con React Flow: le entità più citate e le relazioni fra loro. */
export default function GraphPanel() {
  const sources = useKnowledgeStore((s) => s.sources);
  const graph = useKnowledgeStore((s) => s.graph);
  const loading = useKnowledgeStore((s) => s.graphLoading);
  const error = useKnowledgeStore((s) => s.graphError);
  const sourceId = useKnowledgeStore((s) => s.graphSourceId);
  const loadGraph = useKnowledgeStore((s) => s.loadGraph);
  const [chosenId, setChosenId] = useState<string | null>(null);

  useEffect(() => {
    void loadGraph(sourceId);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  // Le posizioni dipendono solo dai dati: scegliere un nodo NON rimescola il disegno.
  const layout = useMemo(() => {
    if (!graph) return null;
    const max = Math.max(1, ...graph.nodes.map((n) => n.mentions));
    const boxed = graph.nodes.map((n) => ({ ...n, box: nodeBox(n.name, n.mentions, max) }));
    const pos = new Map(forceLayout(boxed, graph.edges).map((p) => [p.id, p]));
    return { boxed, pos, max };
  }, [graph]);

  const neighbours = useMemo(() => {
    const set = new Set<string>();
    if (!graph || !chosenId) return set;
    for (const e of graph.edges) {
      if (e.source === chosenId) set.add(e.target);
      if (e.target === chosenId) set.add(e.source);
    }
    return set;
  }, [graph, chosenId]);

  const { nodes, edges } = useMemo(() => {
    if (!graph || !layout) return { nodes: [] as Node<PillData>[], edges: [] as Edge<LinkData>[] };
    const flowNodes: Node<PillData>[] = layout.boxed.map((n) => {
      const p = layout.pos.get(n.id) ?? { x: 0, y: 0 };
      return {
        id: n.id, type: "pill", position: { x: p.x - n.box.w / 2, y: p.y - n.box.h / 2 },
        data: { label: n.name, type: n.type, font: n.box.font, w: n.box.w, mentions: n.mentions, chosen: n.id === chosenId, dim: !!chosenId && n.id !== chosenId && !neighbours.has(n.id) },
      };
    });
    const flowEdges: Edge<LinkData>[] = graph.edges.map((e) => {
      const active = !!chosenId && (e.source === chosenId || e.target === chosenId);
      return { id: e.id, type: "floating", source: e.source, target: e.target, label: e.keywords || undefined, data: { weight: e.weight, active, dim: !!chosenId && !active } };
    });
    return { nodes: flowNodes, edges: flowEdges };
  }, [graph, layout, chosenId, neighbours]);

  const chosen: KgNode | null = graph?.nodes.find((n) => n.id === chosenId) ?? null;
  const links = useMemo(() => (graph && chosen ? connectionsOf(chosen.id, graph.nodes, graph.edges) : []), [graph, chosen]);
  const partial = !!graph && graph.nodes.length < graph.total_entities;
  const types = useMemo(() => Array.from(new Set(graph?.nodes.map((n) => n.type) ?? [])).sort(), [graph]);
  const ready = sources.filter((s) => s.has_graph);

  return (
    <div className="flex h-full min-h-[420px] flex-col gap-3">
      <div className="flex flex-wrap items-end gap-3">
        <div className="min-w-[220px] flex-1">
          <Select
            label="Mostra il grafo di"
            value={sourceId ?? ""}
            onChange={(e) => {
              setChosenId(null);
              void loadGraph(e.target.value || null);
            }}
          >
            <option value="">Tutte le fonti</option>
            {ready.map((s) => (
              <option key={s.id} value={s.id}>{sourceOptionLabel(s)}</option>
            ))}
          </Select>
        </div>
        {loading && <Loader2 className="mb-2 h-4 w-4 animate-spin text-text-muted" aria-label="Caricamento" />}
        {graph && (
          <p className="mb-2 text-2xs text-text-muted" aria-live="polite">
            {graph.nodes.length} entità e {graph.edges.length} relazioni mostrate
            {partial && ` (le ${graph.nodes.length} più citate su ${graph.total_entities})`}
          </p>
        )}
      </div>

      {error && <p role="alert" className="text-xs text-status-error">{error}</p>}

      {graph && graph.nodes.length === 0 && !loading && !error ? (
        <div className="flex flex-1 items-center justify-center rounded-xl border border-border text-sm text-text-secondary">
          Il grafo è vuoto: indicizza una fonte dalla scheda «Fonti».
        </div>
      ) : (
        <div className="relative min-h-[420px] flex-1 overflow-hidden rounded-xl border border-border bg-surface-sunken" data-testid="graph-canvas">
          <ReactFlow
            nodes={nodes}
            edges={edges}
            nodeTypes={nodeTypes}
            edgeTypes={edgeTypes}
            fitView
            fitViewOptions={{ padding: 0.15 }}
            minZoom={0.15}
            maxZoom={2}
            nodesConnectable={false}
            elementsSelectable
            onNodeClick={(_e, node) => setChosenId((cur) => (cur === node.id ? null : node.id))}
            onPaneClick={() => setChosenId(null)}
            proOptions={{ hideAttribution: true }}
          >
            <Background color="#2a2a31" gap={24} />
            <Controls showInteractive={false} />
            <MiniMap pannable zoomable nodeColor={(n) => typeColor(String((n.data as PillData | undefined)?.type ?? ""))} maskColor="rgba(0,0,0,0.6)" />
          </ReactFlow>
          {chosen && (
            <aside className="absolute bottom-3 left-3 max-h-[60%] max-w-sm overflow-y-auto rounded-lg border border-border bg-surface-raised p-3 text-xs shadow-panel" aria-live="polite">
              <p className="font-medium text-text-primary">{chosen.name}</p>
              <p className="text-2xs" style={{ color: typeColor(chosen.type) }}>{chosen.type} · citata {chosen.mentions} {chosen.mentions === 1 ? "volta" : "volte"}</p>
              {chosen.description && <p className="mt-1.5 text-text-secondary">{chosen.description}</p>}
              <p className="mt-2 text-2xs uppercase tracking-wide text-text-muted">{links.length ? `Collegamenti (${links.length})` : "Nessun collegamento in questa vista"}</p>
              <ul className="mt-1 space-y-1">
                {links.map((l) => (
                  <li key={l.id} className="text-text-secondary">
                    <span className="font-medium text-text-primary">{l.other}</span>
                    {l.keywords && <span className="text-accent-hover"> · {l.keywords}</span>}
                    {l.description && <span className="block text-text-muted">{l.description}</span>}
                  </li>
                ))}
              </ul>
            </aside>
          )}
        </div>
      )}

      {graph && graph.nodes.length > 0 && (
        <div className="space-y-1.5 text-2xs text-text-muted">
          <p>
            <span className="text-text-secondary">Come leggerlo:</span> testo più grande = entità citata più volte · linea più spessa = legame
            citato più volte · clic su un nodo per evidenziare solo i suoi collegamenti (e leggerli qui sotto) · clic nello sfondo per tornare alla vista completa.
          </p>
          {types.length > 0 && (
            <ul className="flex flex-wrap gap-x-3 gap-y-1" aria-label="Legenda dei tipi">
              {types.map((t) => (
                <li key={t} className="flex items-center gap-1">
                  <span className="inline-block h-2 w-2 rounded-full" style={{ background: typeColor(t) }} aria-hidden />
                  {t}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
