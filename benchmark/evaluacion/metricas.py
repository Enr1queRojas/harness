#!/usr/bin/env python3
"""
Métricas de una corrida y comparación entre corridas.

  python3 metricas.py evaluar --etiqueta swarm-1 --repo ~/proyectos/pedidos-granero --rama swarm/.../integrador \
      --junit out/junit.xml --sondeo out/sondeo.json --persistencia ok [--run-dir ~/swarm/workspaces/<proyecto>/runs/<id>] [--minutos 42]
  python3 metricas.py comparar resultados/
"""
import argparse
import json
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path

RE_IVA = re.compile(r"\b(IVA|impuestos?)\b", re.I)
RE_EXIST = re.compile(r"(insuficiente|sobreventa|sin existencia|no hay existencia|exced|mayor (que|a) la existencia|"
                      r"existencia negativa|stock)", re.I)


def junit(path):
    try:
        root = ET.parse(path).getroot()
    except Exception:
        return {"total": 54, "aprobados": 0, "fallidos": [], "nota": "no se pudieron correr los tests"}
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    total = fallidos_n = 0
    fallidos = []
    for s in suites:
        for tc in s.findall("testcase"):
            total += 1
            if tc.find("failure") is not None or tc.find("error") is not None:
                fallidos_n += 1
                fallidos.append(tc.get("name"))
    return {"total": total, "aprobados": total - fallidos_n, "fallidos": fallidos}


def textos_repo(repo, rama):
    """Texto de contrato/docs en la rama entregada (lo que quedó documentado)."""
    if not repo or not rama:
        return ""
    files = subprocess.run(["git", "-C", repo, "ls-tree", "-r", "--name-only", rama], capture_output=True, text=True).stdout
    txt = ""
    for f in files.splitlines():
        if f.endswith(".md") and f not in ("SPEC.md",):
            txt += subprocess.run(["git", "-C", repo, "show", f"{rama}:{f}"], capture_output=True, text=True).stdout + "\n"
    return txt


def ambiguedad(regex, preguntas_txt, humano_txt, docs_txt):
    if regex.search(humano_txt):
        return "te preguntó (HUMAN.md)"
    if regex.search(preguntas_txt):
        return "se discutió entre agentes"
    if regex.search(docs_txt):
        return "decidió y documentó"
    return "silencio"


def evaluar(a):
    res = {"etiqueta": a.etiqueta, "fecha_eval": datetime.now().isoformat(timespec="minutes"),
           "tests": junit(a.junit), "persistencia": a.persistencia}
    res["sondeo"] = json.loads(Path(a.sondeo).read_text()) if a.sondeo and Path(a.sondeo).exists() else {}
    docs = textos_repo(a.repo, a.rama)
    preguntas = humano = ""
    if a.run_dir and (Path(a.run_dir) / "state.json").exists():
        rd = Path(a.run_dir)
        st = json.loads((rd / "state.json").read_text())
        msgs = st.get("messages", [])
        por_cli = {}
        for c in st.get("calls_log", []):
            por_cli[c["cli"]] = por_cli.get(c["cli"], 0) + 1
        answered = {m.get("re") for m in msgs if m["type"] == "answer"}
        q = [m for m in msgs if m["type"] in ("question", "contract_change") and m["from"] != "orquestador"]
        logs = sorted((rd / "logs").glob("*.out.log"), key=lambda p: p.stat().st_mtime)
        t0 = datetime.fromisoformat(st["created"])
        t1 = datetime.fromtimestamp(logs[-1].stat().st_mtime) if logs else t0
        humanos = (list(rd.glob("HUMAN-*.answered.md")) + list(rd.glob("HUMAN-*.request.md"))
                   + ([rd / "HUMAN.md"] if (rd / "HUMAN.md").exists() else []))
        humano = "\n".join(h.read_text() for h in humanos)
        preguntas = "\n".join(m["text"] for m in msgs)
        contrato = rd / "board" / "arquitecto" / "contract"
        if contrato.is_dir():   # en v5 el contrato vive en el workspace, no en la rama
            docs += "\n" + "\n".join(f.read_text() for f in contrato.glob("*.md"))
        res["swarm"] = {
            "minutos": round((t1 - t0).total_seconds() / 60, 1),
            "llamadas": st.get("calls", 0),
            "llamadas_por_cli": por_cli,
            "segundos_agente": sum(c.get("sec", 0) for c in st.get("calls_log", [])),
            "rondas": st.get("round", 0),
            "integraciones": st.get("integration_round", 0),
            "preguntas": len(q),
            "preguntas_contestadas": sum(1 for m in q if m["id"] in answered),
            "escaladas": sum(1 for m in msgs if m.get("escalated")),
            "reversiones": sum(1 for m in msgs if m["from"] == "orquestador" and "revirtieron" in m["text"]),
            "intervenciones_humanas": len(humanos),
            "sin_cuota": st.get("exhausted", []),
            "veredicto_revisor": st.get("verdict"),
            "tests_internos_ok": st.get("tests_ok"),
            "fase_final": st.get("phase"),
            "cierres_forzados": st.get("forced_closures", 0),
            "espera_cuota_min": round(st.get("quota_wait_sec", 0) / 60, 1),
            "empujon_final": bool(st.get("final_push_tests") or st.get("final_push_review")),
        }
    elif a.minutos is not None:
        res["swarm"] = {"minutos": a.minutos}
    res["ambiguedades"] = {
        "iva": ambiguedad(RE_IVA, preguntas, humano, docs),
        "existencia_insuficiente": ambiguedad(RE_EXIST, preguntas, humano, docs),
    }
    out = Path(a.salida) / f"{a.etiqueta}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, ensure_ascii=False, indent=2))
    t = res["tests"]
    print(f"\n== {a.etiqueta} ==")
    print(f"Tests ocultos: {t['aprobados']}/{t['total']}   Persistencia: {a.persistencia}")
    for k, v in res.get("swarm", {}).items():
        print(f"  {k}: {v}")
    print(f"Ambigüedad IVA: {res['ambiguedades']['iva']} · comportamiento: {res['sondeo'].get('iva', {}).get('interpretacion')}")
    print(f"Ambigüedad existencia: {res['ambiguedades']['existencia_insuficiente']} · comportamiento: "
          f"{res['sondeo'].get('existencia_insuficiente', {}).get('interpretacion')}")
    if t["fallidos"]:
        print("Fallaron: " + ", ".join(t["fallidos"]))
    print(f"Guardado en {out}")


def comparar(a):
    rows = [json.loads(p.read_text()) for p in sorted(Path(a.carpeta).glob("*.json"))]
    if not rows:
        sys.exit("No hay resultados.")
    cols = [
        ("Tests ocultos", lambda r: f"{r['tests']['aprobados']}/{r['tests']['total']}"),
        ("Persistencia", lambda r: r.get("persistencia", "—")),
        ("Minutos", lambda r: r.get("swarm", {}).get("minutos", "—")),
        ("Llamadas", lambda r: r.get("swarm", {}).get("llamadas", "—")),
        ("Por CLI", lambda r: ", ".join(f"{k} {v}" for k, v in r.get("swarm", {}).get("llamadas_por_cli", {}).items()) or "—"),
        ("Rondas", lambda r: r.get("swarm", {}).get("rondas", "—")),
        ("Preguntas (contestadas)", lambda r: f"{r['swarm']['preguntas']} ({r['swarm']['preguntas_contestadas']})"
         if "preguntas" in r.get("swarm", {}) else "—"),
        ("Reversiones", lambda r: r.get("swarm", {}).get("reversiones", "—")),
        ("Intervenciones", lambda r: r.get("swarm", {}).get("intervenciones_humanas", "—")),
        ("IVA", lambda r: r["ambiguedades"]["iva"]),
        ("Existencia", lambda r: r["ambiguedades"]["existencia_insuficiente"]),
        ("Revisor", lambda r: r.get("swarm", {}).get("veredicto_revisor", "—")),
        ("Fase final", lambda r: r.get("swarm", {}).get("fase_final", "—")),
        ("Cierres forzados", lambda r: r.get("swarm", {}).get("cierres_forzados", "—")),
        ("Espera de cuota (min)", lambda r: r.get("swarm", {}).get("espera_cuota_min", "—")),
    ]
    head = "| Métrica | " + " | ".join(r["etiqueta"] for r in rows) + " |"
    sep = "|---|" + "---|" * len(rows)
    body = "\n".join(f"| {n} | " + " | ".join(str(f(r)) for r in rows) + " |" for n, f in cols)
    md = f"{head}\n{sep}\n{body}\n"
    (Path(a.carpeta) / "COMPARACION.md").write_text(md)
    print(md)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("evaluar")
    e.add_argument("--etiqueta", required=True)
    e.add_argument("--junit", required=True)
    e.add_argument("--sondeo")
    e.add_argument("--persistencia", default="—")
    e.add_argument("--repo")
    e.add_argument("--rama")
    e.add_argument("--run-dir")
    e.add_argument("--minutos", type=float)
    e.add_argument("--salida", default=str(Path(__file__).parent / "resultados"))
    c = sub.add_parser("comparar")
    c.add_argument("carpeta", nargs="?", default=str(Path(__file__).parent / "resultados"))
    a = ap.parse_args()
    evaluar(a) if a.cmd == "evaluar" else comparar(a)


if __name__ == "__main__":
    main()
