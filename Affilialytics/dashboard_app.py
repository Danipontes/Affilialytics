import re
import time
from io import BytesIO
from urllib.parse import quote_plus

import requests
import pandas as pd
import streamlit as st
import matplotlib.pyplot as plt

# =========================================================
# CONFIGURAÇÕES GERAIS
# =========================================================
OPENALEX_BASE = "https://api.openalex.org"
PER_PAGE = 200
SLEEP_SEC = 0.10

APP_NAME = "Affilialytics"
st.set_page_config(page_title=APP_NAME, layout="wide")

# =========================================================
# FUNÇÕES DE API (OpenAlex)
# =========================================================
def safe_get(url: str, max_retries: int = 6, timeout: int = 30) -> dict:
    """GET com retry simples (429 e 5xx)."""
    for attempt in range(1, max_retries + 1):
        try:
            r = requests.get(url, timeout=timeout)
            if r.status_code == 200:
                return r.json()

            if r.status_code in (429, 500, 502, 503, 504):
                time.sleep(min(2 ** attempt, 20))
                continue

            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
        except requests.RequestException:
            time.sleep(min(2 ** attempt, 20))
    raise RuntimeError(f"Falha após {max_retries} tentativas: {url}")


def normalize_orcid(orcid_url_or_id: str):
    """Extrai ORCID (0000-0000-0000-0000)."""
    if not orcid_url_or_id:
        return None
    s = str(orcid_url_or_id).strip()
    s = s.replace("https://orcid.org/", "").replace("http://orcid.org/", "")
    m = re.match(r"^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$", s)
    return s if m else None


def extract_doi(doi_value):
    """Normaliza DOI para string simples."""
    if not doi_value:
        return None
    s = str(doi_value).strip()
    s = s.replace("https://doi.org/", "").replace("http://doi.org/", "")
    return s if "/" in s else None


def extract_author_h_index(author_obj: dict):
    """h-index em author['summary_stats']['h_index'] (quando existir)."""
    summary = author_obj.get("summary_stats") or {}
    return summary.get("h_index")


def extract_work_concepts(work: dict, top_n: int = 5):
    """
    Extrai conceitos do work (work.concepts), ordena por score.
    Retorna: top_concept, top_concept_score, concepts_top5_str
    """
    concepts = work.get("concepts") or []
    if not concepts:
        return None, None, None

    concepts_sorted = sorted(concepts, key=lambda x: x.get("score", 0), reverse=True)
    top = concepts_sorted[0]
    top_name = top.get("display_name")
    top_score = top.get("score")

    top_list = concepts_sorted[:top_n]
    concepts_top = "; ".join(
        f"{c.get('display_name')} ({c.get('score', 0):.2f})"
        for c in top_list
        if c.get("display_name")
    )
    return top_name, top_score, concepts_top


def find_institution_by_name(institution_name: str, mailto: str = ""):
    """Busca instituição por nome (top 5) e retorna best + alternatives."""
    mailto_param = f"&mailto={quote_plus(mailto)}" if mailto else ""
    q = quote_plus(institution_name)
    url = f"{OPENALEX_BASE}/institutions?search={q}&per-page=5{mailto_param}"
    data = safe_get(url)
    results = data.get("results", [])
    if not results:
        raise ValueError(f"Nenhuma instituição encontrada para: {institution_name}")

    best = results[0]
    alternatives = [
        {
            "display_name": r.get("display_name"),
            "id": r.get("id"),
            "ror": r.get("ror"),
            "country_code": r.get("country_code"),
            "works_count": r.get("works_count"),
        }
        for r in results
    ]
    return best, alternatives


def fetch_all_authors_for_institution(institution_openalex_id: str, mailto: str = ""):
    """Busca todos autores associados à instituição (affiliations.institution.id) paginando por cursor."""
    mailto_param = f"&mailto={quote_plus(mailto)}" if mailto else ""
    authors = []
    cursor = "*"

    while True:
        url = (
            f"{OPENALEX_BASE}/authors?"
            f"filter=affiliations.institution.id:{quote_plus(institution_openalex_id)}"
            f"&per-page={PER_PAGE}"
            f"&cursor={quote_plus(cursor)}"
            f"{mailto_param}"
        )
        data = safe_get(url)
        authors.extend(data.get("results", []))

        next_cursor = (data.get("meta") or {}).get("next_cursor")
        if not next_cursor:
            break
        cursor = next_cursor
        time.sleep(SLEEP_SEC)

    return authors


def fetch_works_by_orcid(orcid: str, author_info: dict, mailto: str = "", max_works_per_author=None):
    """Coleta works por ORCID e devolve linhas flat com dados do autor repetidos."""
    mailto_param = f"&mailto={quote_plus(mailto)}" if mailto else ""
    rows = []
    cursor = "*"
    total_collected = 0

    while True:
        url = (
            f"{OPENALEX_BASE}/works?"
            f"filter=authorships.author.orcid:{orcid}"
            f"&per-page={PER_PAGE}"
            f"&cursor={quote_plus(cursor)}"
            f"{mailto_param}"
        )
        data = safe_get(url)
        results = data.get("results", [])

        for w in results:
            top_concept, top_concept_score, concepts_top5 = extract_work_concepts(w, top_n=5)

            rows.append({
                # Autor/Instituição (repetem por work — ok)
                "institution_query": author_info["institution_query"],
                "institution_selected": author_info["institution_selected"],
                "institution_openalex_id": author_info["institution_openalex_id"],
                "author_display_name": author_info["author_display_name"],
                "author_openalex_id": author_info["author_openalex_id"],
                "orcid": author_info["orcid"],
                "works_count": author_info["works_count"],
                "author_cited_by_count": author_info["author_cited_by_count"],
                "h_index": author_info["h_index"],

                # Work
                "work_openalex_id": w.get("id"),
                "title": w.get("title"),
                "publication_year": w.get("publication_year"),
                "doi": extract_doi(w.get("doi")),
                "work_cited_by_count": w.get("cited_by_count"),
                "type": w.get("type"),
                "host_venue": (w.get("host_venue") or {}).get("display_name"),

                # Conceitos/área do work
                "work_top_concept": top_concept,
                "work_top_concept_score": top_concept_score,
                "work_concepts_top5": concepts_top5,
            })

        total_collected += len(results)
        if max_works_per_author and total_collected >= max_works_per_author:
            break

        next_cursor = (data.get("meta") or {}).get("next_cursor")
        if not next_cursor:
            break
        cursor = next_cursor
        time.sleep(SLEEP_SEC)

    if max_works_per_author:
        return rows[:max_works_per_author]
    return rows


# =========================================================
# EXPORT (Excel em memória)
# =========================================================
def df_to_excel_bytes(df: pd.DataFrame, sheet_name: str = "dados") -> bytes:
    """Converte DataFrame em Excel (bytes) para download no Streamlit."""
    bio = BytesIO()
    with pd.ExcelWriter(bio, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name=sheet_name)
    return bio.getvalue()


# =========================================================
# DASHBOARD (funções de plot)
# =========================================================
def plot_line_series(x, y, xlabel, ylabel, title):
    fig = plt.figure()
    plt.plot(x, y)
    plt.xlabel(xlabel)
    plt.ylabel(ylabel)
    plt.title(title)
    st.pyplot(fig)
    plt.close(fig)


def plot_barh_series(labels, values, xlabel, title):
    fig = plt.figure()
    plt.barh(labels[::-1], values[::-1])
    plt.xlabel(xlabel)
    plt.title(title)
    st.pyplot(fig)
    plt.close(fig)


def dashboard_view(df: pd.DataFrame):
    """Mostra filtros + KPIs + gráficos."""
    if df is None or df.empty:
        st.info("Sem dados para analisar. Vá em **Coleta** ou faça upload do Excel.")
        return

    COL_YEAR = "publication_year"
    COL_AUTHOR = "author_display_name"
    COL_ORCID = "orcid"
    COL_DOI = "doi"
    COL_WCIT = "work_cited_by_count"
    COL_H = "h_index"
    COL_TYPE = "type"
    COL_VENUE = "host_venue"
    COL_CONCEPT = "work_top_concept"

    # Normalizar numéricos
    for col in [COL_YEAR, COL_WCIT, "works_count", "author_cited_by_count", COL_H]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")

    st.subheader("Filtros")
    c1, c2, c3, c4 = st.columns(4)

    years = sorted([int(y) for y in df[COL_YEAR].dropna().unique()]) if COL_YEAR in df else []
    if years:
        year_min, year_max = min(years), max(years)
        year_range = c1.slider("Ano de publicação", year_min, year_max, (year_min, year_max))
    else:
        year_range = None
        c1.write("Sem anos válidos.")

    types = sorted(df[COL_TYPE].dropna().unique()) if COL_TYPE in df else []
    selected_types = c2.multiselect("Tipo (work)", types, default=[])

    venues = sorted(df[COL_VENUE].dropna().unique()) if COL_VENUE in df else []
    selected_venues = c3.multiselect("Venue", venues, default=[])

    concepts = sorted(df[COL_CONCEPT].dropna().unique()) if COL_CONCEPT in df else []
    selected_concepts = c4.multiselect("Conceito (work)", concepts, default=[])

    with st.expander("Filtro por autor (opcional)"):
        authors = sorted(df[COL_AUTHOR].dropna().unique()) if COL_AUTHOR in df else []
        selected_authors = st.multiselect("Autores", authors, default=[])

    only_with_doi = st.checkbox("Apenas works com DOI", value=False)

    f = df.copy()
    if year_range and COL_YEAR in f:
        f = f[(f[COL_YEAR] >= year_range[0]) & (f[COL_YEAR] <= year_range[1])]
    if selected_types and COL_TYPE in f:
        f = f[f[COL_TYPE].isin(selected_types)]
    if selected_venues and COL_VENUE in f:
        f = f[f[COL_VENUE].isin(selected_venues)]
    if selected_concepts and COL_CONCEPT in f:
        f = f[f[COL_CONCEPT].isin(selected_concepts)]
    if only_with_doi and COL_DOI in f:
        f = f[f[COL_DOI].notna() & (f[COL_DOI].astype(str).str.len() > 0)]
    if selected_authors and COL_AUTHOR in f:
        f = f[f[COL_AUTHOR].isin(selected_authors)]

    st.divider()

    k1, k2, k3, k4, k5 = st.columns(5)
    n_works = len(f)
    n_authors = f[COL_ORCID].nunique() if COL_ORCID in f else f[COL_AUTHOR].nunique()
    n_dois = f[COL_DOI].dropna().nunique() if COL_DOI in f else 0
    sum_cit = int(f[COL_WCIT].fillna(0).sum()) if COL_WCIT in f else 0

    if COL_H in f and COL_AUTHOR in f:
        h_median = f[[COL_AUTHOR, COL_H]].drop_duplicates()[COL_H].median()
    else:
        h_median = None

    k1.metric("Autores (únicos)", f"{n_authors:,}".replace(",", "."))
    k2.metric("Works", f"{n_works:,}".replace(",", "."))
    k3.metric("DOIs (únicos)", f"{n_dois:,}".replace(",", "."))
    k4.metric("Citações (soma works)", f"{sum_cit:,}".replace(",", "."))
    k5.metric("H-index (mediana)", f"{h_median:.1f}" if pd.notna(h_median) else "—")

    st.divider()

    g1, g2 = st.columns(2)
    if COL_YEAR in f:
        works_by_year = f.groupby(COL_YEAR, dropna=True).size().sort_index()
        with g1:
            plot_line_series(works_by_year.index, works_by_year.values, "Ano", "Works", "Works por ano")

    if COL_YEAR in f and COL_WCIT in f:
        cit_by_year = f.groupby(COL_YEAR)[COL_WCIT].sum().sort_index()
        with g2:
            plot_line_series(cit_by_year.index, cit_by_year.values, "Ano", "Citações (soma)", "Citações por ano (works)")

    g3, g4 = st.columns(2)
    if COL_AUTHOR in f and COL_WCIT in f:
        top_auth = f.groupby(COL_AUTHOR)[COL_WCIT].sum().sort_values(ascending=False).head(15)
        with g3:
            plot_barh_series(top_auth.index.tolist(), top_auth.values.tolist(), "Citações (soma)", "Top 15 autores por citações (works)")

    if COL_VENUE in f:
        top_venues = f[COL_VENUE].fillna("—").value_counts().head(15)
        with g4:
            plot_barh_series(top_venues.index.tolist(), top_venues.values.tolist(), "Works", "Top 15 venues por works")

    g5, g6 = st.columns(2)
    if COL_CONCEPT in f:
        top_concepts = f[COL_CONCEPT].fillna("—").value_counts().head(15)
        with g5:
            plot_barh_series(top_concepts.index.tolist(), top_concepts.values.tolist(), "Works", "Top 15 conceitos (work_top_concept)")

    if COL_AUTHOR in f and COL_WCIT in f:
        agg = f.groupby(COL_AUTHOR).agg(works=("work_openalex_id", "count"), citations=(COL_WCIT, "sum")).reset_index()
        with g6:
            fig = plt.figure()
            plt.scatter(agg["works"], agg["citations"])
            plt.xlabel("Works por autor")
            plt.ylabel("Citações (soma)")
            plt.title("Works vs Citações por autor")
            st.pyplot(fig)
            plt.close(fig)

    st.divider()
    st.subheader("Tabela (dados filtrados)")
    st.dataframe(f, use_container_width=True, height=420)

    st.download_button(
        "Baixar CSV (dados filtrados)",
        data=f.to_csv(index=False).encode("utf-8"),
        file_name="affilialytics_filtrado.csv",
        mime="text/csv",
        key="download_csv_filtered"
    )


# =========================================================
# UI PRINCIPAL
# =========================================================
st.markdown(f"# {APP_NAME}")
st.caption("Consulta institucional (ORCID/DOI) via OpenAlex + Exportação + Dashboard em um único app.")

menu = st.sidebar.radio("Navegação", ["📥 Coleta (OpenAlex)", "📊 Dashboard"], index=0)

# Estado do app (para compartilhar dados entre as páginas)
if "df_result" not in st.session_state:
    st.session_state.df_result = pd.DataFrame()
if "excel_bytes" not in st.session_state:
    st.session_state.excel_bytes = None
if "excel_filename" not in st.session_state:
    st.session_state.excel_filename = "affilialytics.xlsx"

# =========================
# PÁGINA: COLETA
# =========================
if menu == "📥 Coleta (OpenAlex)":
    st.subheader("Consulta por instituição")

    with st.form("collect_form"):
        institution_name = st.text_input("Nome da instituição", value="")
        mailto = st.text_input("E-mail (mailto) — recomendado", value="")
        colA, colB, colC = st.columns(3)
        max_orcids = colA.number_input("Limite de ORCIDs (teste)", min_value=1, max_value=5000, value=10, step=1)
        max_works_per_author = colB.number_input("Limite de works por autor (teste)", min_value=1, max_value=5000, value=200, step=50)
        only_with_doi = colC.checkbox("Somente works com DOI", value=False)

        submitted = st.form_submit_button("🔎 Consultar e gerar tabela")

    if submitted:
        if not institution_name.strip():
            st.error("Informe o nome da instituição.")
            st.stop()

        try:
            with st.spinner("Buscando instituição no OpenAlex..."):
                best, alternatives = find_institution_by_name(institution_name.strip(), mailto=mailto.strip())

            inst_id = best.get("id")
            inst_name = best.get("display_name")

            st.success(f"Instituição selecionada: **{inst_name}**")
            with st.expander("Ver alternativas (top 5)"):
                st.dataframe(pd.DataFrame(alternatives), use_container_width=True)

            with st.spinner("Coletando autores afiliados... (pode demorar em instituições grandes)"):
                authors_raw = fetch_all_authors_for_institution(inst_id, mailto=mailto.strip())

            orcid_to_author = {}
            for a in authors_raw:
                orcid = normalize_orcid(a.get("orcid") or "")
                if not orcid:
                    continue
                if orcid not in orcid_to_author:
                    orcid_to_author[orcid] = {
                        "institution_query": institution_name.strip(),
                        "institution_selected": inst_name,
                        "institution_openalex_id": inst_id,
                        "author_display_name": a.get("display_name"),
                        "author_openalex_id": a.get("id"),
                        "orcid": orcid,
                        "works_count": a.get("works_count"),
                        "author_cited_by_count": a.get("cited_by_count"),
                        "h_index": extract_author_h_index(a),
                    }

            orcids_unique = sorted(orcid_to_author.keys())[: int(max_orcids)]
            st.info(
                f"Autores retornados (inclui sem ORCID): **{len(authors_raw)}** | "
                f"ORCIDs usados (modo teste): **{len(orcids_unique)}**"
            )

            flat_rows = []
            progress = st.progress(0)
            status = st.empty()

            for idx, orcid in enumerate(orcids_unique, start=1):
                info = orcid_to_author[orcid]
                status.write(f"Coletando works {idx}/{len(orcids_unique)} — {info['author_display_name']} ({orcid})")
                rows = fetch_works_by_orcid(
                    orcid=orcid,
                    author_info=info,
                    mailto=mailto.strip(),
                    max_works_per_author=int(max_works_per_author) if max_works_per_author else None,
                )
                flat_rows.extend(rows)
                progress.progress(int(idx / len(orcids_unique) * 100))
                time.sleep(SLEEP_SEC)

            df = pd.DataFrame(flat_rows)

            if only_with_doi and "doi" in df.columns:
                df = df[df["doi"].notna() & (df["doi"].astype(str).str.len() > 0)]

            ordered_cols = [
                "institution_query",
                "institution_selected",
                "institution_openalex_id",
                "author_display_name",
                "author_openalex_id",
                "orcid",
                "works_count",
                "author_cited_by_count",
                "h_index",
                "work_openalex_id",
                "title",
                "publication_year",
                "doi",
                "work_cited_by_count",
                "type",
                "host_venue",
                "work_top_concept",
                "work_top_concept_score",
                "work_concepts_top5",
            ]
            ordered_cols = [c for c in ordered_cols if c in df.columns]
            df = df.reindex(columns=ordered_cols)

            st.session_state.df_result = df
            st.session_state.excel_bytes = df_to_excel_bytes(df, sheet_name="dados")
            st.session_state.excel_filename = (
                f"affilialytics_{re.sub(r'[^A-Za-z0-9_-]+', '_', institution_name.strip())[:50]}.xlsx"
            )

            st.success(f"Tabela gerada com **{len(df)}** works.")
            st.dataframe(df, use_container_width=True, height=420)

            st.caption("Dica: use o bloco **Download** abaixo, ou vá para **Dashboard** para analisar os dados.")

        except Exception as e:
            st.error(f"Erro: {e}")

    # ✅ BLOCO DOWNLOAD (fica sempre visível na página Coleta)
    st.divider()
    st.subheader("Download")

    if st.session_state.excel_bytes and not st.session_state.df_result.empty:
        st.download_button(
            "⬇️ Baixar Excel (aba 'dados')",
            data=st.session_state.excel_bytes,
            file_name=st.session_state.excel_filename,
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key="download_excel_main"
        )
    else:
        st.info("Gere a tabela primeiro para habilitar o download.")


# =========================
# PÁGINA: DASHBOARD
# =========================
elif menu == "📊 Dashboard":
    st.subheader("Dashboard")
    st.write("Você pode analisar os **dados coletados agora** ou fazer upload de um Excel previamente gerado.")

    use_current = st.checkbox("Usar dados coletados nesta sessão", value=not st.session_state.df_result.empty)

    df_dash = None
    if use_current and not st.session_state.df_result.empty:
        df_dash = st.session_state.df_result
        st.success("Usando dados coletados nesta sessão.")
    else:
        up = st.file_uploader("Upload do Excel (aba 'dados')", type=["xlsx"])
        if up:
            try:
                df_dash = pd.read_excel(up, sheet_name="dados")
                st.success("Excel carregado com sucesso.")
            except Exception as e:
                st.error(f"Não consegui ler a aba 'dados': {e}")
                df_dash = None

    dashboard_view(df_dash)