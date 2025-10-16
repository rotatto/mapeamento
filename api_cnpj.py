# -*- coding: utf-8 -*-
"""
API para consultar CNPJ -> geocoding (CNPJá) -> buscar leads por prefixo de lat/lon
-> calcular média DIC/FIC por lead no banco.

Depende das mesmas variáveis do seu script:
  - .env em ENV_PATH
  - CNPJA_API_KEY
  - DATABASE_URL (Postgres)
"""

import os
import re
import pathlib
import requests
import pandas as pd
from typing import List, Optional, Any, Dict

from fastapi import FastAPI, Query, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from sqlalchemy import create_engine, text, bindparam
from dotenv import load_dotenv

# =====================
# Config
# =====================
TIMEOUT = 30
ENV_PATH = r"C:\Temp\admin\api\.env"
DEFAULT_PRECISION_DECIMALS = 3
DEFAULT_LIMIT_LB_PN = 200

# Opcional: pasta de saída (csv) igual ao script CLI
OUT_DIR = pathlib.Path("_out")
OUT_DIR.mkdir(exist_ok=True)

# =====================
# Helpers
# =====================
def first_of(data: Dict[str, Any], paths: List[str], default: Any = "") -> Any:
    for path in paths:
        cur: Any = data
        ok = True
        for p in path.split("."):
            if isinstance(cur, dict) and p in cur:
                cur = cur[p]
            else:
                ok = False
                break
        if ok and cur not in (None, "", [], {}):
            return cur
    return default

def join_nonempty(parts, sep=", "):
    return sep.join([str(p) for p in parts if p not in (None, "", [], {})])

def latlon_prefix(value: Any, decimals: int = DEFAULT_PRECISION_DECIMALS) -> Optional[str]:
    if value is None:
        return None
    try:
        return f"{float(value):.{decimals}f}"
    except Exception:
        return None

def make_engine_from_env(db_url: str):
    """
    Usa psycopg3 (psycopg) por padrão; se não houver, tenta pg8000.
    Também converte asyncpg -> psycopg e ssl=require -> sslmode=require.
    Define search_path=intel_lead via options (sem precisar de SET search_path).
    """
    url = db_url.replace("+asyncpg", "+psycopg").replace("ssl=require", "sslmode=require")

    try:
        import psycopg  # noqa: F401
        chosen = "psycopg"
    except ImportError:
        try:
            import pg8000  # noqa: F401
            url = url.replace("+psycopg", "+pg8000")
            chosen = "pg8000"
        except ImportError as e:
            raise RuntimeError("Nenhum driver Postgres disponível. Instale 'psycopg[binary]' ou 'pg8000'.") from e

    engine = create_engine(
        url,
        pool_pre_ping=True,
        connect_args={"options": "-c search_path=intel_lead"}
    )
    # smoke test
    with engine.connect() as conn:
        conn.exec_driver_sql("SELECT 1")
    return engine

def select_lb_pn_by_prefix(engine, lat_prefix: str, lon_prefix: str, limit: int):
    sql = text("""
        SELECT
            lb.*,
            pn.latitude  AS pn_latitude,
            pn.longitude AS pn_longitude,
            pn.pn_id     AS pn_pn_id
        FROM lead_bruto lb
        JOIN ponto_notavel pn ON lb.pn_con = pn.pn_id
        WHERE CAST(pn.latitude  AS TEXT) LIKE :lat_like
          AND CAST(pn.longitude AS TEXT) LIKE :lon_like
        ORDER BY pn.pn_id
        LIMIT :limit;
    """)
    with engine.begin() as conn:
        df = pd.read_sql(
            sql, conn,
            params={"lat_like": f"{lat_prefix}%", "lon_like": f"{lon_prefix}%", "limit": int(limit)}
        )
    return df

def update_lb_latlon_from_pn(engine) -> int:
    sql = text("""
        WITH atualiza AS (
            UPDATE lead_bruto lb
               SET latitude  = pn.latitude,
                   longitude = pn.longitude
              FROM ponto_notavel pn
             WHERE lb.pn_con = pn.pn_id
               AND (lb.latitude IS NULL OR lb.longitude IS NULL)
         RETURNING 1
        )
        SELECT COUNT(*) AS linhas FROM atualiza;
    """)
    with engine.begin() as conn:
        res = conn.execute(sql).mappings().first()
        return int(res["linhas"] if res and "linhas" in res else 0)

def select_dic_fic_media_by_lb_ids(engine, lb_ids: List[str], exigir_12_meses: bool = True) -> pd.DataFrame:
    if not lb_ids:
        return pd.DataFrame(columns=["id", "meses_com_dados", "dic_med", "fic_med"])

    base_sql = """
        SELECT
          lb.id,
          COUNT(DISTINCT lqm.mes)         AS meses_com_dados,
          ROUND(AVG(lqm.dic::numeric), 3) AS dic_med,
          ROUND(AVG(lqm.fic::numeric), 3) AS fic_med
        FROM lead_bruto lb
        JOIN lead_qualidade_mensal lqm
          ON lqm.lead_bruto_id = lb.id
        WHERE lqm.mes BETWEEN 1 AND 12
          AND lb.id IN :ids
        GROUP BY lb.id
    """
    if exigir_12_meses:
        base_sql += "\nHAVING COUNT(DISTINCT lqm.mes) = 12"

    stmt = text(base_sql).bindparams(bindparam("ids", expanding=True))
    with engine.begin() as conn:
        df = pd.read_sql(stmt, conn, params={"ids": list(lb_ids)})
    return df

# =====================
# FastAPI
# =====================
app = FastAPI(title="CNPJ → Consumo API", version="1.0.0")

# CORS (ajuste os domínios conforme necessário)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # troque por ["http://localhost:3000"] etc. em produção
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

class ConsultaResponse(BaseModel):
    cnpj: str
    empresa: dict
    geocoding: dict
    prefixos: dict
    parametros: dict
    update_aplicado: bool
    lb_pn_count: int
    lb_pn_rows: list
    dicfic_count: int
    dicfic_rows: list
    arquivos_csv: dict

@app.get("/v1/consulta/{cnpj}", response_model=ConsultaResponse)
def consultar_cnpj(
    cnpj: str,
    update: bool = Query(False, description="Se true, atualiza lat/lon de lead_bruto a partir de ponto_notavel quando NULL"),
    decimals: int = Query(DEFAULT_PRECISION_DECIMALS, ge=1, le=6, description="Casas decimais para o prefixo de lat/lon"),
    limit: int = Query(DEFAULT_LIMIT_LB_PN, ge=1, le=5000, description="Limite de linhas no SELECT lb+pn"),
    exigir_12_meses: bool = Query(True, description="Exigir 12 meses completos para média DIC/FIC")
):
    # Sanitiza CNPJ
    cnpj_num = re.sub(r"\D", "", cnpj or "")
    if len(cnpj_num) != 14:
        raise HTTPException(status_code=400, detail="CNPJ inválido. Envie 14 dígitos (com ou sem máscara).")

    # ENV
    load_dotenv(ENV_PATH)
    api_key = os.getenv("CNPJA_API_KEY")
    db_url = os.getenv("DATABASE_URL")
    if not api_key:
        raise HTTPException(status_code=500, detail="CNPJA_API_KEY não configurada.")
    if not db_url:
        raise HTTPException(status_code=500, detail="DATABASE_URL não configurada.")

    # 1) CNPJá
    base_url = f"https://api.cnpja.com/office/{cnpj_num}"
    params = {"geocoding": "true", "strategy": "CACHE_IF_FRESH", "maxAge": "7"}
    headers = {
        "Authorization": api_key,
        "Accept": "application/json",
        "User-Agent": "youon-internal/1.0",
        "Connection": "close",
    }
    try:
        resp = requests.get(base_url, headers=headers, params=params, timeout=TIMEOUT)
        if resp.status_code == 401:
            raise HTTPException(status_code=401, detail="Não autorizado na CNPJá (verifique a chave).")
        if resp.status_code == 404:
            raise HTTPException(status_code=404, detail="CNPJ não encontrado na CNPJá.")
        if resp.status_code == 429:
            raise HTTPException(status_code=429, detail="Rate limit da CNPJá atingido.")
        resp.raise_for_status()
        data = resp.json()
    except requests.exceptions.RequestException as e:
        raise HTTPException(status_code=502, detail=f"Erro chamando CNPJá: {e}")

    # Empresa / endereço
    empresa = {
        "razao_social": first_of(data, ["company.name", "legalName", "name"]),
        "nome_fantasia": first_of(data, ["alias", "company.alias", "tradeName", "nomeFantasia"]),
        "situacao": first_of(data, ["status.text", "company.status.text", "status"]),
        "situacao_desde": first_of(data, ["statusDate"]),
        "abertura": first_of(data, ["founded", "company.opening", "opening", "company.founded"]),
        "atualizado_em": first_of(data, ["updated"]),
        "endereco": join_nonempty([
            first_of(data, ["address.street"]),
            first_of(data, ["address.number"]),
            first_of(data, ["address.district"]),
            first_of(data, ["address.city"]),
            first_of(data, ["address.state"]),
            first_of(data, ["address.zip"]),
        ]),
        "complemento": first_of(data, ["address.details"]),
    }
    lat = first_of(data, ["address.latitude"])
    lon = first_of(data, ["address.longitude"])

    if lat in ("", None) or lon in ("", None):
        # retorna somente o bloco de empresa se sem geocoding
        return ConsultaResponse(
            cnpj=cnpj_num,
            empresa=empresa,
            geocoding={"latitude": lat, "longitude": lon},
            prefixos={"lat": None, "lon": None},
            parametros={"decimals": decimals, "limit": limit},
            update_aplicado=False,
            lb_pn_count=0,
            lb_pn_rows=[],
            dicfic_count=0,
            dicfic_rows=[],
            arquivos_csv={}
        )

    lat_pfx = latlon_prefix(lat, decimals)
    lon_pfx = latlon_prefix(lon, decimals)
    if not lat_pfx or not lon_pfx:
        raise HTTPException(status_code=500, detail="Falha ao formar prefixo de lat/lon.")

    # 2) DB
    engine = make_engine_from_env(db_url)

    # 3) (opcional) atualizar lat/lon de lead_bruto quando NULL
    update_aplicado = False
    if update:
        try:
            _qtd = update_lb_latlon_from_pn(engine)
            update_aplicado = True
        except Exception as e:
            # Não derruba a requisição; apenas informa
            update_aplicado = False

    # 4) Select lb + pn por prefixo
    df_lbpn = select_lb_pn_by_prefix(engine, lat_pfx, lon_pfx, limit=limit)
    lbpn_rows = df_lbpn.to_dict(orient="records") if not df_lbpn.empty else []

    # salva CSV (opcional)
    salvar_lbpn = None
    if not df_lbpn.empty:
        salvar_lbpn = str((OUT_DIR / f"lb_pn_{cnpj_num}.csv").resolve())
        df_lbpn.to_csv(salvar_lbpn, index=False, encoding="utf-8-sig")

    # 5) Médias DIC/FIC para os IDs encontrados
    df_dicfic = pd.DataFrame()
    if not df_lbpn.empty and "id" in df_lbpn.columns:
        lb_ids = list({str(x) for x in df_lbpn["id"].dropna().astype(str).tolist()})
        df_dicfic = select_dic_fic_media_by_lb_ids(engine, lb_ids, exigir_12_meses=exigir_12_meses)

    dicfic_rows = df_dicfic.to_dict(orient="records") if not df_dicfic.empty else []
    salvar_dicfic = None
    if not df_dicfic.empty:
        salvar_dicfic = str((OUT_DIR / f"dicfic_media_{cnpj_num}.csv").resolve())
        df_dicfic.to_csv(salvar_dicfic, index=False, encoding="utf-8-sig")

    return ConsultaResponse(
        cnpj=cnpj_num,
        empresa=empresa,
        geocoding={"latitude": lat, "longitude": lon},
        prefixos={"lat": lat_pfx, "lon": lon_pfx},
        parametros={"decimals": decimals, "limit": limit, "exigir_12_meses": exigir_12_meses},
        update_aplicado=update_aplicado,
        lb_pn_count=len(lbpn_rows),
        lb_pn_rows=lbpn_rows[:50],  # evita payload gigantes (ajuste se quiser)
        dicfic_count=len(dicfic_rows),
        dicfic_rows=dicfic_rows,
        arquivos_csv={"lb_pn": salvar_lbpn, "dicfic_media": salvar_dicfic}
    )
