# -*- coding: utf-8 -*-
import re
from collections import defaultdict
from typing import Dict, List, Any

from flask import Flask, request, jsonify, render_template_string
import fiona

# >>>>>>>>>>>>>>>>>>>>>>>> CONFIG >>>>>>>>>>>>>>>>>>>>>>>>
GDB_PATH = r"C:\Temp\admin\downloads\Enel_SP_2024.gdb"  # <-- ajuste para o seu caminho .gdb
CEP_FIELD_CANDIDATE = "CEP"  # nome do campo de CEP na BDGD
# <<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<<

app = Flask(__name__)

# Campos mensais (a BDGD usa DIC_01.._12 e FIC_01.._12)
DIC_FIELDS = [f"DIC_{i:02d}" for i in range(1, 13)]
FIC_FIELDS = [f"FIC_{i:02d}" for i in range(1, 13)]

# Alguns campos úteis que costumam existir nas UC/UG
COMMON_FIELDS = [
    "COD_ID", "LGRD", "BRR", "PAC", "PN_CON", "TEN_FORN", "CTMT", "CTAT", "DESCR"
]

HTML_TMPL = """
<!doctype html>
<html lang="pt-br">
<head>
  <meta charset="utf-8">
  <title>Consulta DIC/FIC por CEP - BDGD</title>
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <style>
    :root { --bg:#0b0b0d; --fg:#eaeaea; --muted:#9aa0a6; --card:#15151a; --accent:#badd00; }
    body{font-family:system-ui,Segoe UI,Roboto,Arial; background:var(--bg); color:var(--fg); margin:0; padding:24px;}
    h1{margin:0 0 16px 0; font-size:22px;}
    .card{background:var(--card); padding:16px; border-radius:14px; box-shadow:0 1px 8px rgba(0,0,0,.35); margin-bottom:16px;}
    .row{display:flex; gap:8px; flex-wrap:wrap; align-items:center}
    input,button{padding:10px 12px; border-radius:10px; border:1px solid #2a2a33; background:#0f0f14; color:var(--fg)}
    button{background:var(--accent); color:#15151a; border:none; cursor:pointer; font-weight:600}
    small{color:var(--muted)}
    table{width:100%; border-collapse:collapse; margin-top:10px; font-size:14px;}
    th,td{padding:8px 10px; border-bottom:1px solid #2a2a33; vertical-align:top}
    th{text-align:left; color:#cfcfcf}
    .pill{display:inline-block; padding:2px 8px; border-radius:999px; background:#1b1b22; color:#c7c7d0; font-size:12px; margin-right:6px}
    .muted{color:var(--muted)}
    .right{float:right}
    .grid{display:grid; grid-template-columns: repeat(auto-fit,minmax(220px,1fr)); gap:8px;}
    .kpi{background:#101018; padding:12px; border-radius:12px}
    .kpi b{display:block; font-size:18px}
    .warn{color:#ffd166}
    .ok{color:#80ed99}
    .bad{color:#ff6b6b}
    .mono{font-family:ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", "Courier New", monospace;}
    a{color:#9ab4ff}
  </style>
</head>
<body>
  <div class="card">
    <h1>Consulta DIC/FIC por CEP (BDGD)</h1>
    <form class="row" method="get" action="/">
      <input type="text" name="cep" placeholder="Digite o CEP (apenas números ou com hífen)" value="{{ cep|default('') }}" style="min-width:260px">
      <button type="submit">Buscar</button>
      <small>Base: <span class="mono">{{ gdb_path }}</span></small>
    </form>
    <small>Este formulário busca em TODAS as layers que possuem o campo <b>CEP</b> e retorna registros compatíveis. DIC = horas sem energia; FIC = nº de interrupções.</small>
  </div>

  {% if cep %}
  <div class="card">
    <div class="row">
      <div class="pill">CEP consultado: <b class="mono">{{ cep_digits }}</b></div>
      <div class="pill">Layers com CEP: <b>{{ layers_with_cep|length }}</b></div>
      <div class="pill">Registros encontrados: <b>{{ results|length }}</b></div>
    </div>
    {% if results %}
      <div class="grid" style="margin-top:10px">
        <div class="kpi">
          <small>Média DIC (h/mês) dos resultados</small>
          <b class="{{ 'ok' if kpis.avg_dic < 5 else ('warn' if kpis.avg_dic < 15 else 'bad') }}">{{ "%.2f"|format(kpis.avg_dic) }}</b>
        </div>
        <div class="kpi">
          <small>Média FIC (ocorrências/mês)</small>
          <b class="{{ 'ok' if kpis.avg_fic < 3 else ('warn' if kpis.avg_fic < 6 else 'bad') }}">{{ "%.2f"|format(kpis.avg_fic) }}</b>
        </div>
        <div class="kpi">
          <small>Soma DIC (h) no ano</small>
          <b>{{ "%.2f"|format(kpis.sum_dic) }}</b>
        </div>
        <div class="kpi">
          <small>Soma FIC (ocorrências) no ano</small>
          <b>{{ "%d"|format(kpis.sum_fic) }}</b>
        </div>
      </div>

      <table>
        <thead>
          <tr>
            <th>Layer</th>
            <th>COD_ID / Chaves</th>
            <th>Endereço</th>
            <th>Resumo DIC/FIC</th>
            <th>Mensal (DIC / FIC)</th>
          </tr>
        </thead>
        <tbody>
          {% for r in results %}
          <tr>
            <td>
              <b>{{ r.layer }}</b><br>
              <small class="muted">Tem DIC/FIC: {{ 'Sim' if r.has_dicfic else 'Não' }}</small>
            </td>
            <td>
              <div><b>COD_ID:</b> <span class="mono">{{ r.props.get('COD_ID','-') }}</span></div>
              {% if r.props.get('PAC') %}<div><b>PAC:</b> <span class="mono">{{ r.props.get('PAC') }}</span></div>{% endif %}
              {% if r.props.get('PN_CON') %}<div><b>PN_CON:</b> <span class="mono">{{ r.props.get('PN_CON') }}</span></div>{% endif %}
              {% if r.props.get('TEN_FORN') %}<div><b>TEN_FORN:</b> {{ r.props.get('TEN_FORN') }}</div>{% endif %}
            </td>
            <td>
              <div><b>CEP:</b> <span class="mono">{{ r.cep }}</span></div>
              <div><b>Logradouro:</b> {{ r.props.get('LGRD','-') }}</div>
              <div><b>Bairro:</b> {{ r.props.get('BRR','-') }}</div>
              {% if r.props.get('DESCR') %}<div><b>Descrição:</b> {{ r.props.get('DESCR') }}</div>{% endif %}
            </td>
            <td>
              {% if r.has_dicfic %}
                <div><b>DIC médio (h/mês):</b> {{ "%.2f"|format(r.dic_avg) }}</div>
                <div><b>FIC médio (oc/mês):</b> {{ "%.2f"|format(r.fic_avg) }}</div>
                <div><b>DIC total (h/ano):</b> {{ "%.2f"|format(r.dic_sum) }}</div>
                <div><b>FIC total (oc/ano):</b> {{ "%d"|format(r.fic_sum) }}</div>
              {% else %}
                <span class="muted">Sem DIC/FIC nesta layer.</span>
              {% endif %}
            </td>
            <td>
              {% if r.has_dicfic %}
                <small class="muted">M1..M12</small><br>
                <div class="mono">
                {{ r.dic_list|join(' / ') }}<br>
                {{ r.fic_list|join(' / ') }}
                </div>
              {% else %}-{% endif %}
            </td>
          </tr>
          {% endfor %}
        </tbody>
      </table>
      <small class="muted right">* DIC (horas); FIC (ocorrências). Valores conforme BDGD.</small>
    {% else %}
      <p class="muted">Nenhum registro com este CEP foi encontrado nas layers com campo CEP.</p>
    {% endif %}
  </div>
  {% endif %}

  <div class="card">
    <b>Dica de precisão</b>
    <p class="muted">
      Buscar por <b>COD_ID</b>, <b>PN_CON</b> ou <b>PAC</b> é mais preciso do que por CEP. CEPs podem ser compartilhados.
      Mesmo assim, este app varre todas as layers com <b>CEP</b> e calcula DIC/FIC quando disponíveis.
    </p>
  </div>
</body>
</html>
"""

def only_digits(s: str) -> str:
    return re.sub(r"\D+", "", s or "")

def list_layers_with_cep(gdb_path: str) -> List[str]:
    layers = []
    for layer in fiona.listlayers(gdb_path):
        try:
            with fiona.open(gdb_path, layer=layer) as src:
                # checa se a layer tem um campo 'CEP'
                if any(p["name"].upper() == CEP_FIELD_CANDIDATE.upper() for p in src.schema["properties"].values()
                       ) or CEP_FIELD_CANDIDATE in src.schema["properties"]:
                    # OBS: dependendo do driver, a chave pode ser só o nome em string (sem dict)
                    if CEP_FIELD_CANDIDATE in src.schema["properties"]:
                        layers.append(layer)
                    else:
                        # fallback: confere pela lista de names
                        field_names = []
                        for k, v in src.schema["properties"].items():
                            # Fiona normalmente dá um dict {nome: tipo}, então k é nome
                            field_names.append(k)
                        if CEP_FIELD_CANDIDATE in field_names:
                            layers.append(layer)
        except Exception:
            # Se alguma layer der erro de abertura, apenas pula
            pass
    return layers

def cast_num(x) -> float:
    try:
        if x is None: return 0.0
        return float(x)
    except Exception:
        return 0.0

def scan_layer_for_cep(gdb_path: str, layer: str, cep_digits: str) -> List[Dict[str, Any]]:
    """
    Varre uma layer via Fiona e coleta registros cujo CEP (apenas dígitos) == cep_digits.
    Retorna dicionários com: layer, props essenciais, DIC/FIC lista/soma/média, etc.
    """
    results = []
    with fiona.open(gdb_path, layer=layer) as src:
        # construir lista de campos presentes
        prop_fields = list(src.schema["properties"].keys())
        has_dic = any(f in prop_fields for f in DIC_FIELDS)
        has_fic = any(f in prop_fields for f in FIC_FIELDS)

        for rec in src:
            props = rec.get("properties", {}) or {}
            cep_val = only_digits(str(props.get("CEP", "")))
            if not cep_val:
                continue
            if cep_val != cep_digits:
                continue

            record = {
                "layer": layer,
                "cep": cep_val,
                "props": {k: props.get(k) for k in COMMON_FIELDS if k in props},
                "has_dicfic": has_dic or has_fic,
                "dic_list": [],
                "fic_list": [],
                "dic_sum": 0.0,
                "fic_sum": 0,
                "dic_avg": 0.0,
                "fic_avg": 0.0,
            }

            if has_dic or has_fic:
                dic_vals = [cast_num(props.get(col)) for col in DIC_FIELDS if col in props]
                fic_vals = [cast_num(props.get(col)) for col in FIC_FIELDS if col in props]

                # manter tamanho sempre 12 (preenche com 0.0/0)
                if len(dic_vals) < 12:
                    dic_vals = dic_vals + [0.0] * (12 - len(dic_vals))
                if len(fic_vals) < 12:
                    fic_vals = fic_vals + [0.0] * (12 - len(fic_vals))

                record["dic_list"] = [f"{v:.2f}" for v in dic_vals]
                record["fic_list"] = [f"{int(round(v))}" for v in fic_vals]
                record["dic_sum"] = float(sum(dic_vals))
                record["fic_sum"] = int(round(sum(fic_vals)))
                record["dic_avg"] = record["dic_sum"] / 12.0
                record["fic_avg"] = record["fic_sum"] / 12.0

            results.append(record)
    return results

@app.route("/api/layers-with-cep")
def api_layers_with_cep():
    layers = list_layers_with_cep(GDB_PATH)
    return jsonify({"gdb": GDB_PATH, "layers_with_cep": layers})

@app.route("/api/search")
def api_search():
    cep = request.args.get("cep", "").strip()
    cep_digits = only_digits(cep)
    if not cep_digits:
        return jsonify({"error": "Informe um CEP válido."}), 400

    layers = list_layers_with_cep(GDB_PATH)
    all_results: List[Dict[str, Any]] = []
    for layer in layers:
        try:
            all_results.extend(scan_layer_for_cep(GDB_PATH, layer, cep_digits))
        except Exception as e:
            # continua mesmo se uma layer falhar
            print(f"[WARN] Falha ao varrer layer {layer}: {e}")

    # KPIs agregados
    kpi = {
        "sum_dic": float(sum(r["dic_sum"] for r in all_results if r["has_dicfic"])),
        "sum_fic": int(sum(r["fic_sum"] for r in all_results if r["has_dicfic"])),
        "avg_dic": 0.0,
        "avg_fic": 0.0,
        "count_dicfic": int(sum(1 for r in all_results if r["has_dicfic"]))
    }
    if kpi["count_dicfic"] > 0:
        kpi["avg_dic"] = kpi["sum_dic"] / (12.0 * kpi["count_dicfic"])
        kpi["avg_fic"] = kpi["sum_fic"] / (12.0 * kpi["count_dicfic"])

    return jsonify({
        "gdb": GDB_PATH,
        "cep_query": cep_digits,
        "layers_scanned": layers,
        "results_count": len(all_results),
        "kpi": kpi,
        "results": all_results
    })

@app.route("/", methods=["GET"])
def index():
    cep = request.args.get("cep", "").strip()
    layers = list_layers_with_cep(GDB_PATH)
    results = []
    kpis = {"sum_dic": 0.0, "sum_fic": 0, "avg_dic": 0.0, "avg_fic": 0.0}

    if cep:
        cep_digits = only_digits(cep)
        for layer in layers:
            try:
                results.extend(scan_layer_for_cep(GDB_PATH, layer, cep_digits))
            except Exception as e:
                print(f"[WARN] Falha ao varrer layer {layer}: {e}")

        count_dicfic = sum(1 for r in results if r["has_dicfic"])
        if count_dicfic > 0:
            kpis["sum_dic"] = float(sum(r["dic_sum"] for r in results if r["has_dicfic"]))
            kpis["sum_fic"] = int(sum(r["fic_sum"] for r in results if r["has_dicfic"]))
            kpis["avg_dic"] = kpis["sum_dic"] / (12.0 * count_dicfic)
            kpis["avg_fic"] = kpis["sum_fic"] / (12.0 * count_dicfic)
        return render_template_string(
            HTML_TMPL,
            cep=cep,
            cep_digits=only_digits(cep),
            gdb_path=GDB_PATH,
            layers_with_cep=layers,
            results=results,
            kpis=kpis
        )

    # primeira carga (sem CEP informado)
    return render_template_string(
        HTML_TMPL,
        cep="",
        gdb_path=GDB_PATH,
        layers_with_cep=layers,
        results=[],
        kpis=kpis
    )

if __name__ == "__main__":
    # Ex.: python app.py
    # Acesse http://127.0.0.1:5000/
    app.run(host="127.0.0.1", port=5000, debug=True)
