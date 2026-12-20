import { describe, expect, it } from "vitest";
import { approvalView, hostRunInfo, isHostTool, rememberKindLabel } from "./hostTerminal";

const ap = (details: Record<string, unknown>, tool = "host_terminal_run") => ({ tool, summary: "", details });

describe("hostTerminal", () => {
  it("riconosce lo strumento host", () => {
    expect(isHostTool("host_terminal_run")).toBe(true);
    expect(isHostTool("terminal_run")).toBe(false);
  });
  it("giallo con tipo ricordabile: due scelte", () => {
    const v = approvalView(ap({ risk_level: "yellow", remember_kind: "git_write" }));
    expect(v.host).toBe(true);
    expect(v.approveLabel).toBe("Approva questa volta");
    expect(v.rememberLabel).toBe("git add / commit");
    expect(v.danger).toBe(false);
  });
  it("rosso: pericolo, mai salvabile anche se offerto", () => {
    const v = approvalView(ap({ risk_level: "red", remember_kind: "git_write" }));
    expect(v.danger).toBe(true);
    expect(v.rememberKind).toBeNull();
    expect(v.approveLabel).toBe("Conferma ed esegui");
    expect(v.note).toBeTruthy();
  });
  it("sandbox: nessuna variante host", () => {
    const v = approvalView(ap({ remember_kind: "git_write" }, "terminal_run"));
    expect(v.host).toBe(false);
    expect(v.rememberKind).toBeNull();
    expect(v.banner).toBeNull();
    expect(v.approveLabel).toBe("Approva");
  });
  it("etichette tipo: script e sconosciuto", () => {
    expect(rememberKindLabel("script:C:\\a.py")).toContain("C:\\a.py");
    expect(rememberKindLabel("boh")).toBe("boh");
  });
  it("hostRunInfo", () => {
    expect(hostRunInfo({ tool: "terminal_run", result: { stdout: "" } })).toBeNull();
    const i = hostRunInfo({
      tool: "host_terminal_run",
      result: { host: true, risk: { level: "green" }, orphan_risk: true, timed_out: true },
    })!;
    expect(i.risk).toBe("green");
    expect(i.approval).toBe("Automatico (sola lettura)");
    expect(i.warnings).toHaveLength(2);
    const j = hostRunInfo({ tool: "host_terminal_run", result: { risk: { level: "yellow" }, approval: { id: "x", scope: "chat" } } })!;
    expect(j.approval).toBe("Approvato per la chat");
  });
});
