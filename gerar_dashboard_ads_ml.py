import html
import json
import pathlib
import re
import zipfile
import copy
import math
from datetime import datetime
import unicodedata
import xml.etree.ElementTree as ET
from listing_observation import stock_script


BASE_DIR = pathlib.Path.cwd()
SALES_FILE = BASE_DIR / "vendas.xlsx"
ADS_FILE = BASE_DIR / "publicidade.xlsx"
LOGO_FILE = pathlib.Path(__file__).resolve().parent / "assets" / "logo-un-clic.png"
TACOS_TARGET = 0.03
ADS_DEPENDENCY_ATTENTION = 0.35
ADS_DEPENDENCY_HIGH = 0.50
ADS_DEPENDENCY_CRITICAL = 0.70

NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PKG = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def col_to_num(cell_ref):
    match = re.match(r"([A-Z]+)", cell_ref or "")
    if not match:
        return 0
    number = 0
    for char in match.group(1):
        number = number * 26 + ord(char) - 64
    return number


def sheet_paths(zip_file):
    workbook = ET.fromstring(zip_file.read("xl/workbook.xml"))
    rels = ET.fromstring(zip_file.read("xl/_rels/workbook.xml.rels"))
    relmap = {rel.attrib["Id"]: rel.attrib["Target"] for rel in rels.findall(f"{PKG}Relationship")}
    paths = {}
    for sheet in workbook.find(f"{NS}sheets").findall(f"{NS}sheet"):
        rid = sheet.attrib.get(f"{REL}id")
        target = relmap.get(rid, "")
        if not target.startswith("xl/"):
            target = "xl/" + target.lstrip("/")
        paths[sheet.attrib["name"]] = target
    return paths


def shared_strings(zip_file):
    if "xl/sharedStrings.xml" not in zip_file.namelist():
        return []
    values = []
    with zip_file.open("xl/sharedStrings.xml") as stream:
        for event, elem in ET.iterparse(stream, events=("end",)):
            if elem.tag == f"{NS}si":
                values.append("".join((text.text or "") for text in elem.iter(f"{NS}t")))
                elem.clear()
    return values


def find_sheet_name(path, preferred, contains=None):
    with zipfile.ZipFile(path) as zip_file:
        names = list(sheet_paths(zip_file).keys())
    if preferred in names:
        return preferred
    if contains:
        for name in names:
            lower = name.lower()
            if all(part.lower() in lower for part in contains):
                return name
    raise ValueError(f"Aba nao encontrada. Esperado: {preferred}. Abas disponiveis: {', '.join(names)}")


def has_sheet(path, sheet_name):
    with zipfile.ZipFile(path) as zip_file:
        return sheet_name in sheet_paths(zip_file)


def read_sheet(path, sheet_name):
    with zipfile.ZipFile(path) as zip_file:
        paths = sheet_paths(zip_file)
        if sheet_name not in paths:
            sheet_name = find_sheet_name(path, sheet_name)
        shared = shared_strings(zip_file)
        rows = []
        with zip_file.open(paths[sheet_name]) as stream:
            for event, elem in ET.iterparse(stream, events=("end",)):
                if elem.tag == f"{NS}row":
                    row = {}
                    for cell in elem.findall(f"{NS}c"):
                        col = col_to_num(cell.attrib.get("r", ""))
                        typ = cell.attrib.get("t")
                        value = ""
                        if typ == "inlineStr":
                            value = "".join((text.text or "") for text in cell.iter(f"{NS}t"))
                        else:
                            node = cell.find(f"{NS}v")
                            if node is not None and node.text is not None:
                                value = node.text
                                if typ == "s":
                                    try:
                                        value = shared[int(value)]
                                    except Exception:
                                        pass
                        row[col] = value
                    rows.append((int(elem.attrib.get("r", "0") or 0), row))
                    elem.clear()
        return rows


def number(value):
    if value in (None, "", "-", " "):
        return 0.0
    try:
        return float(str(value).replace(",", "."))
    except Exception:
        return 0.0


def reported_nonnegative(value):
    """A blank or malformed report metric is unknown, never a measured zero."""
    raw = text(value)
    if not raw:
        return None
    try:
        parsed = float(raw.replace(",", "."))
    except ValueError:
        return None
    return parsed if math.isfinite(parsed) and parsed >= 0 else None


def text(value):
    return "" if value is None else str(value).strip()


def deduplicate_ads_rows(ads_rows):
    deduped_rows = []
    seen = {}
    duplicate_examples = []
    removed_rows = 0
    removed_revenue = 0.0
    removed_investment = 0.0
    removed_clicks = 0.0
    removed_impressions = 0.0
    removed_sales = 0.0

    for row_number, row in ads_rows:
        if row_number < 3:
            deduped_rows.append((row_number, row))
            continue
        code = text(row.get(5)).upper()
        if not code.startswith("MLB"):
            deduped_rows.append((row_number, row))
            continue
        key = tuple(row.get(col, "") for col in range(1, 21))
        first_seen_row = seen.get(key)
        if first_seen_row is not None:
            removed_rows += 1
            removed_revenue += number(row.get(12))
            removed_investment += number(row.get(13))
            removed_impressions += number(row.get(7))
            removed_clicks += number(row.get(8))
            removed_sales += number(row.get(18))
            if len(duplicate_examples) < 12:
                duplicate_examples.append({
                    "code": code,
                    "campaign": text(row.get(3)),
                    "status": text(row.get(6)),
                    "firstRow": first_seen_row,
                    "removedRow": row_number,
                    "adsRevenue": number(row.get(12)),
                    "investment": number(row.get(13)),
                })
            continue
        seen[key] = row_number
        deduped_rows.append((row_number, row))
    return deduped_rows, {
        "hasDuplicates": removed_rows > 0,
        "removedRows": removed_rows,
        "removedRevenue": removed_revenue,
        "removedInvestment": removed_investment,
        "removedImpressions": removed_impressions,
        "removedClicks": removed_clicks,
        "removedAdsSales": removed_sales,
        "examples": duplicate_examples,
    }


def detect_ads_period(ads_rows):
    date_from = None
    date_to = None
    months = {"jan": 1, "fev": 2, "mar": 3, "abr": 4, "mai": 5, "may": 5, "jun": 6, "jul": 7, "ago": 8, "aug": 8, "set": 9, "sep": 9, "out": 10, "oct": 10, "nov": 11, "dez": 12, "dec": 12}
    for row_number, row in ads_rows:
        if row_number < 3:
            continue
        raw_from = text(row.get(1))
        raw_to = text(row.get(2))
        match_from = re.match(r"(\d{1,2})-([A-Za-z]{3})-(\d{4})", raw_from)
        if match_from and match_from.group(2).lower() in months:
            parsed_from = datetime(int(match_from.group(3)), months[match_from.group(2).lower()], int(match_from.group(1)))
            date_from = parsed_from if date_from is None or parsed_from < date_from else date_from
        match_to = re.match(r"(\d{1,2})-([A-Za-z]{3})-(\d{4})", raw_to)
        if match_to and match_to.group(2).lower() in months:
            parsed_to = datetime(int(match_to.group(3)), months[match_to.group(2).lower()], int(match_to.group(1)))
            date_to = parsed_to if date_to is None or parsed_to > date_to else date_to
    return {
        "dateFrom": date_from.strftime("%Y-%m-%d") if date_from else "",
        "dateTo": date_to.strftime("%Y-%m-%d") if date_to else "",
    }


def validate_ads_period_rows(ads_rows, period):
    """Do not sum overlapping or different Ads windows as one report."""
    for row_number, row in ads_rows:
        if row_number < 3 or not text(row.get(5)).upper().startswith("MLB"):
            continue
        row_period = detect_ads_period([(row_number, row)])
        if row_period != period:
            raise ValueError(f"Relatorio Ads contem periodos diferentes na linha {row_number}.")


def validate_ads_columns(ads_rows):
    header = next((row for row_number, row in ads_rows if row_number == 2), {})
    expected = {
        3: "campanha", 4: "titulo do anuncio patrocinado", 5: "codigo do anuncio",
        6: "status", 7: "impressoes", 8: "cliques", 12: "receita",
        13: "investimento", 18: "vendas por publicidade",
        19: "receita por vendas diretas", 20: "receita por vendas indiretas",
    }
    for column, label in expected.items():
        actual = unicodedata.normalize("NFKD", text(header.get(column))).encode("ascii", "ignore").decode().lower()
        actual = " ".join(actual.split())
        if not actual.startswith(label):
            raise ValueError(f"Coluna {column} do relatorio Ads mudou: esperado {label}.")


def parse_ml_date(value):
    raw = text(value).lower()
    if not raw:
        return 0
    months = {
        "janeiro": 1,
        "fevereiro": 2,
        "março": 3,
        "marco": 3,
        "abril": 4,
        "maio": 5,
        "junho": 6,
        "julho": 7,
        "agosto": 8,
        "setembro": 9,
        "outubro": 10,
        "novembro": 11,
        "dezembro": 12,
    }
    match = re.search(r"(\d{1,2}) de ([a-zç]+) de (\d{4})(?:\s+(\d{1,2}):(\d{2}))?", raw)
    if not match:
        return 0
    day = int(match.group(1))
    month = months.get(match.group(2), 0)
    year = int(match.group(3))
    hour = int(match.group(4) or 0)
    minute = int(match.group(5) or 0)
    return year * 100000000 + month * 1000000 + day * 10000 + hour * 100 + minute


def parse_ml_datetime(value):
    raw = text(value).lower()
    if not raw:
        return None
    months = {
        "janeiro": 1,
        "fevereiro": 2,
        "marÃ§o": 3,
        "marco": 3,
        "abril": 4,
        "maio": 5,
        "junho": 6,
        "julho": 7,
        "agosto": 8,
        "setembro": 9,
        "outubro": 10,
        "novembro": 11,
        "dezembro": 12,
    }
    match = re.search(r"(\d{1,2}) de ([a-zÃ§]+) de (\d{4})(?:\s+(\d{1,2}):(\d{2}))?", raw)
    if not match:
        return None
    month = months.get(match.group(2), 0)
    if not month:
        return None
    return datetime(
        int(match.group(3)),
        month,
        int(match.group(1)),
        int(match.group(4) or 0),
        int(match.group(5) or 0),
    )


def is_active_status(value):
    raw = text(value).lower()
    if not raw:
        return False
    return raw.startswith("ativo") or raw.startswith("ativa")


def logo_data_uri():
    if not LOGO_FILE.exists():
        return ""
    import base64
    return "data:image/png;base64," + base64.b64encode(LOGO_FILE.read_bytes()).decode("ascii")


def decision(item):
    investment = item["investment"]
    total_revenue = item["totalRevenue"]
    tacos = item["tacos"]
    units = item["units"]
    campaign = item["campaign"].lower()
    ads_revenue = item.get("adsRevenue", 0)
    cvr = item.get("cvr", 0)

    if investment > 0 and total_revenue <= 0:
        return "Investigar urgente", "Investiu, mas nao apareceu venda total no relatorio."
    if investment > 0 and ads_revenue <= 0:
        return "Pausar ou revisar", "Tem gasto em ADS sem venda atribuida."
    if investment == 0 and units > 0:
        return "Oportunidade", "Vende sem ADS; avaliar campanha se houver estoque e margem."
    if investment > 0 and tacos > 0.03:
        return "Otimizar", "TACOS acima da meta de 3%."
    if investment > 0 and tacos <= 0.03 and ads_revenue > 0:
        if tacos <= 0.02 and cvr >= 0.06:
            return "Manter assim", "Saudavel; priorizar itens com maior necessidade e voltar se metricas mudarem."
        return "Manter", "Dentro da meta; avaliar margem e estoque antes de subir verba."
    if "inativo" in campaign and units > 0:
        return "Oportunidade", "Produto vende, mas esta inativo em campanha."
    return "Investigar", "Dados insuficientes para decisao automatica."


def ctr_class(ctr_percent):
    if ctr_percent < 2:
        return "Baixo"
    if ctr_percent < 3:
        return "Regular"
    if ctr_percent < 4:
        return "Bom"
    return "Otimo"


def cvr_class(cvr_percent):
    if cvr_percent <= 0:
        return "Sem conversao"
    if cvr_percent < 3:
        return "Baixa"
    if cvr_percent < 6:
        return "Regular"
    if cvr_percent < 10:
        return "Boa"
    if cvr_percent < 15:
        return "Muito boa"
    return "Excelente"


def ads_dependency_state(ratio):
    ratio = ratio or 0
    if ratio >= ADS_DEPENDENCY_CRITICAL:
        return "critical"
    if ratio >= ADS_DEPENDENCY_HIGH:
        return "high"
    if ratio >= ADS_DEPENDENCY_ATTENTION:
        return "attention"
    return "healthy"


def ads_dependency_label(ratio):
    return {
        "critical": "Dependencia Ads critica",
        "high": "Dependencia Ads alta",
        "attention": "Dependencia Ads em atencao",
        "healthy": "Dependencia Ads saudavel",
    }[ads_dependency_state(ratio)]


def confidence_label(item):
    score = 0
    reasons = []
    validations = []
    clicks = item.get("clicks", 0) or 0
    impressions = item.get("impressions", 0) or 0
    ads_sales = item.get("adsSales", 0) or 0
    units = item.get("units", 0) or 0
    if clicks >= 80:
        score += 2
        reasons.append("volume de cliques forte")
    elif clicks >= 30:
        score += 1
        reasons.append("volume de cliques suficiente")
    else:
        validations.append("amostra de cliques ainda pequena")
    if impressions >= 1000:
        score += 1
        reasons.append("boa exposicao")
    elif impressions:
        validations.append("impressoes ainda limitadas")
    if ads_sales >= 3 or units >= 5:
        score += 1
        reasons.append("base de vendas minimamente consistente")
    elif ads_sales or units:
        validations.append("base de vendas ainda curta")
    if item.get("possibleCatalog") or (item.get("adCount", 0) or 0) > 1:
        score -= 2
        validations.append("mais de um MLB no agrupamento; conferir anuncio por anuncio")
    if item.get("salesCoverageComplete") is False:
        score -= 2
        validations.append("snapshot de vendas parcial; faturamento e TACOS ainda nao estao fechados")
    if score >= 3:
        return "forte", reasons or ["base consistente"], validations
    if score >= 1:
        return "provavel", reasons or ["ha sinais uteis"], validations
    return "hipotese", reasons or ["sinais inconclusivos"], validations


def diagnosis_hypotheses(item):
    hypotheses = []
    investment = item.get("investment", 0) or 0
    ads_revenue = item.get("adsRevenue", 0) or 0
    ctr_label = item.get("ctrClass", "")
    cvr_label = item.get("cvrClass", "")
    if investment > 0 and ads_revenue <= 0:
        hypotheses.append("o gasto nao mostrou retorno atribuivel; revisar campanha, termos e anuncio")
    if ctr_label == "Baixo" and (item.get("impressions", 0) or 0) >= 1000:
        hypotheses.append("baixa atratividade no resultado de busca: imagem principal, titulo ou oferta")
    if ctr_label in ("Bom", "Otimo") and cvr_label in ("Sem conversao", "Baixa"):
        hypotheses.append("o problema mais provavel esta depois do clique: pagina, preco, prazo ou variacao")
    if cvr_label in ("Muito boa", "Excelente") and (item.get("tacos", 0) or 0) > TACOS_TARGET:
        hypotheses.append("o item vende, mas o custo da campanha esta pesado para a receita total")
    if (item.get("adsDependencyRatio", 0) or 0) >= ADS_DEPENDENCY_HIGH:
        hypotheses.append("o produto depende de ADS e merece reforco organico para reduzir risco")
    if item.get("possibleCatalog"):
        hypotheses.append("a leitura agregada pode esconder diferenca entre MLBs do mesmo SKU")
    return list(dict.fromkeys(hypotheses))[:5] or ["sem hipotese dominante alem da leitura principal"]


def suggested_test_order(item):
    steps = []
    ctr_label = item.get("ctrClass", "")
    cvr_label = item.get("cvrClass", "")
    if ctr_label == "Baixo" and (item.get("impressions", 0) or 0) >= 1000:
        steps.extend(["testar primeiro a imagem principal", "depois testar o titulo", "em seguida validar preco e oferta"])
        if (item.get("investment", 0) or 0) > 0:
            steps.append("so depois revisar campanha, segmentacao e amplitude do trafego")
    elif ctr_label in ("Bom", "Otimo") and cvr_label in ("Sem conversao", "Baixa"):
        steps.extend(["validar primeiro preco, oferta e reputacao", "depois revisar pagina e variacoes"])
    elif cvr_label in ("Muito boa", "Excelente") and (item.get("tacos", 0) or 0) > TACOS_TARGET:
        steps.extend(["testar primeiro verba, CPC e segmentacao", "depois revisar oferta se o custo continuar pesado"])
    if (item.get("adsDependencyRatio", 0) or 0) >= ADS_DEPENDENCY_HIGH:
        steps.append("trabalhar ganho organico antes de escalar mais verba")
    if not steps:
        steps = [part.strip(" .") for part in str(item.get("recommendation") or item.get("reason") or "Monitorar").split("|") if part.strip()]
    return list(dict.fromkeys(steps))[:5]


def reading_summary(item):
    if item.get("salesCoverageComplete") is False:
        return "leitura parcial: Ads esta atualizado, mas o faturamento ainda nao terminou de ser coletado"
    investment = item.get("investment", 0) or 0
    ads_revenue = item.get("adsRevenue", 0) or 0
    if investment > 0 and (item.get("totalRevenue", 0) or 0) <= 0:
        return "gasto detectado sem venda total no cruzamento atual"
    if investment > 0 and ads_revenue <= 0:
        return "gasto sem venda ADS atribuida; desperdicio provavel ate validacao"
    if item.get("ctrClass") == "Baixo" and item.get("cvrClass") in ("Boa", "Muito boa", "Excelente"):
        return "atratividade fraca, mas pos-clique saudavel"
    if item.get("ctrClass") in ("Bom", "Otimo") and item.get("cvrClass") in ("Sem conversao", "Baixa"):
        return "anuncio chama clique, mas a oferta nao fecha bem"
    if (item.get("tacos", 0) or 0) > TACOS_TARGET and item.get("cvrClass") in ("Muito boa", "Excelente"):
        return "produto converte, mas o custo da verba esta pesado"
    if item.get("possibleCatalog"):
        return "leitura agregada pode esconder diferenca entre anuncios do mesmo SKU"
    return "leitura intermediaria; cruzar oferta, campanha e anuncio antes de concluir"


def apply_alerts(item):
    alerts = []
    recommendations = []
    investment = item.get("investment", 0) or 0
    total_revenue = item.get("totalRevenue", 0) or 0
    ads_revenue = item.get("adsRevenue", 0) or 0
    units = item.get("units", 0) or 0
    impressions = item.get("impressions", 0) or 0
    clicks = item.get("clicks", 0) or 0
    tacos = item.get("tacos", 0) or 0
    ctr = item.get("ctr", 0) or 0
    cvr = item.get("cvr", 0) or 0
    cpc = item.get("cpc", 0) or 0
    max_cpc = item.get("maxCpc", 0) or 0
    ads_dependency = item.get("adsDependencyRatio", 0) or 0

    ctr_label = ctr_class(ctr * 100) if item.get("adsCtrAvailable") is not False else "N/D"
    cvr_label = cvr_class(cvr * 100) if item.get("adsCvrAvailable") is not False else "N/D"
    item["ctrClass"] = ctr_label
    item["cvrClass"] = cvr_label
    item["adsDependencyState"] = ads_dependency_state(ads_dependency)
    item["adsDependencyLabel"] = ads_dependency_label(ads_dependency)

    if investment > 0 and total_revenue <= 0:
        if item.get("salesRevenueComplete") is False:
            alerts.append("Receita da venda não atribuída ao MLB no XLSX")
        else:
            alerts.append("Sem linha de venda no XLSX" if item.get("salesCoverageComplete") is False else "Investimento sem venda total")
        recommendations.append("Conferir a cobertura do relatório de vendas, período, MLB/SKU e campanha.")
    if investment > 0 and ads_revenue <= 0:
        alerts.append("Investimento sem venda ADS")
        recommendations.append("Revisar campanha/anuncio antes de manter verba.")
    if investment > 0 and tacos > 0.03:
        alerts.append("TACOS acima de 3%")
        recommendations.append("Otimizar verba, segmentacao, CPC ou oferta.")
    if clicks >= 50 and cpc > 0 and max_cpc > 0 and cpc > max_cpc * 1.5:
        if 0 < tacos <= 0.03 and cvr_label in ("Boa", "Muito boa", "Excelente"):
            alerts.append("CPC acima do calculado")
            recommendations.append("CPC ficou acima do calculo, mas TACOS/CVR estao saudaveis; validar formula antes de agir.")
        else:
            alerts.append("CPC acima do sustentavel")
            recommendations.append("Verificar CPC, termos e segmentacao; nao decidir por CPC isolado.")
    if clicks >= 20 and investment > 0 and ads_revenue <= 0:
        alerts.append("Clique pago sem venda ADS")
        recommendations.append("Termo/anuncio provavelmente ruim; isolar, reduzir ou pausar ate validar.")
    if ctr_label in ("Bom", "Otimo") and cvr_label in ("Sem conversao", "Baixa") and clicks >= 50:
        alerts.append("CTR bom e CVR baixo")
        recommendations.append("Anuncio atrai, mas a pagina/oferta nao convence.")
    if ctr_label == "Baixo" and cvr_label in ("Boa", "Muito boa", "Excelente") and impressions >= 1000:
        alerts.append("CTR baixo e CVR alto")
        recommendations.append("Poucos clicam, mas quem clica compra; se for prioridade, pesquisar palavras e melhorar atratividade sem mexer agressivamente.")
    elif impressions >= 1000 and ctr_label == "Baixo":
        alerts.append("CTR baixo com muitas impressoes")
        recommendations.append("Revisar imagem, titulo, preco, frete e relevancia.")
    if clicks >= 50 and cvr_label in ("Sem conversao", "Baixa"):
        alerts.append("CVR baixo com volume de cliques")
        recommendations.append("Revisar preco, prazo, reputacao, pagina, variacoes e oferta.")
    if ctr_label in ("Bom", "Otimo") and cvr_label in ("Boa", "Muito boa", "Excelente") and investment > 0 and 0 < tacos <= 0.03:
        alerts.append("Candidato a escala")
        recommendations.append("Validar margem, estoque e aumentar verba gradualmente.")
    if cvr_label in ("Muito boa", "Excelente") and tacos > 0.03:
        alerts.append("CVR alto com TACOS ruim")
        recommendations.append("Produto vende, mas clique/campanha esta caro ou margem nao cobre.")
    if cvr_label in ("Sem conversao", "Baixa") and investment > 0 and ads_revenue > 0 and 0 < tacos <= 0.03:
        alerts.append("CVR baixo com TACOS bom")
        recommendations.append("Nao pausar automaticamente; pode ter baixo volume ou ticket alto.")
    if investment == 0 and units > 0:
        alerts.append("Venda sem ADS")
        recommendations.append("Avaliar campanha se houver margem e estoque.")
    if total_revenue > 0 and ads_dependency >= ADS_DEPENDENCY_CRITICAL:
        alerts.append("Dependencia critica de ADS")
        recommendations.append("Validar pagina, SEO interno e oferta para reduzir risco comercial.")
    elif total_revenue > 0 and ads_dependency >= ADS_DEPENDENCY_HIGH:
        alerts.append("Dependencia alta de ADS")
        recommendations.append("Trabalhar ganho organico antes de escalar verba.")
    elif total_revenue > 0 and ads_dependency >= ADS_DEPENDENCY_ATTENTION:
        alerts.append("Dependencia de ADS em atencao")
        recommendations.append("Acompanhar se a pagina sustenta venda organica.")
    if item.get("priceAboveAverage"):
        alerts.append("Preco acima da media")
        recommendations.append("Ultimo preco ficou mais de 5% acima da media; verificar promocao/preco.")
    if item.get("salesPaceAlert"):
        alerts.append("Tempo sem venda acima da media")
        recommendations.append("Produto esta ha mais tempo sem vender do que o ritmo medio; verificar preco, promocao ou estoque.")
    if item.get("possibleCatalog"):
        alerts.append("Possivel catalogo/sincronizado")
        recommendations.append("SKU aparece ligado a mais de um MLB; validar catalogo, buy box ou anuncios sincronizados no Mercado Livre.")

    if not alerts:
        if investment > 0 and ads_revenue > 0 and 0 < tacos <= 0.03:
            alerts.append("Dentro da meta")
            recommendations.append("Manter e acompanhar margem/estoque.")
        else:
            alerts.append("Sem alerta critico")
            recommendations.append("Monitorar.")

    item["alerts"] = alerts
    item["alertText"] = " | ".join(alerts)
    item["recommendation"] = " | ".join(dict.fromkeys(recommendations))
    confidence, reasons, validations = confidence_label(item)
    item["confidence"] = confidence
    item["confidenceReasons"] = reasons
    item["validationPoints"] = validations
    item["diagnosticSummary"] = reading_summary(item)
    item["diagnosisHypotheses"] = diagnosis_hypotheses(item)
    item["testOrder"] = suggested_test_order(item)


def mark_possible_catalog(items):
    sku_codes = {}
    for item in items:
        sku = item.get("sku")
        code = item.get("code")
        if sku and code:
            sku_codes.setdefault(sku, set()).add(code)
    possible_skus = {sku for sku, codes in sku_codes.items() if len(codes) > 1}
    for item in items:
        item["possibleCatalog"] = bool(item.get("sku") in possible_skus)


def mark_condition_context(items):
    condition_codes = {}
    family_variations = {}
    family_conditions = {}
    for item in items:
        family_id = str(item.get("familyId") or item.get("family_id") or "").strip()
        user_product_id = str(item.get("userProductId") or item.get("user_product_id") or "").strip()
        code = str(item.get("code") or "").strip()
        if user_product_id and code:
            condition_codes.setdefault(user_product_id, set()).add(code)
        if family_id and user_product_id:
            family_variations.setdefault(family_id, set()).add(user_product_id)
        if family_id and code:
            family_conditions.setdefault(family_id, set()).add(code)

    for item in items:
        family_id = str(item.get("familyId") or item.get("family_id") or "").strip()
        family_name = str(item.get("familyName") or item.get("family_name") or "").strip()
        user_product_id = str(item.get("userProductId") or item.get("user_product_id") or "").strip()
        user_product_name = str(item.get("userProductName") or item.get("user_product_name") or "").strip()
        catalog_product_id = str(item.get("catalogProductId") or item.get("catalog_product_id") or "").strip()
        codes = sorted(condition_codes.get(user_product_id, set())) if user_product_id else []
        variations = sorted(family_variations.get(family_id, set())) if family_id else []
        family_codes = sorted(family_conditions.get(family_id, set())) if family_id else []
        item["familyId"] = family_id
        item["familyName"] = family_name
        item["userProductId"] = user_product_id
        item["userProductName"] = user_product_name
        item["catalogProductId"] = catalog_product_id
        item["catalogListing"] = bool(item.get("catalogListing") or item.get("catalog_listing"))
        item["familyVariationIds"] = variations
        item["familyVariationCount"] = len(variations)
        item["familyConditionCodes"] = family_codes
        item["familyConditionCount"] = len(family_codes)
        item["familyLabel"] = f"Familia {family_id}" if family_id else "Familia nao informada"
        item["conditionCodes"] = codes
        item["conditionCount"] = len(codes)
        item["conditionLabel"] = (
            f"{user_product_id} · {len(codes)} opcao(oes)"
            if user_product_id
            else "Sem vinculo MLBU"
        )
        item["catalogLabel"] = (
            f"Catalogo {catalog_product_id}"
            if catalog_product_id
            else ("Catalogo sincronizado" if item["catalogListing"] else "Fora do catalogo")
        )


def apply_sku_campaign_context(items):
    sku_active_campaigns = {}
    for item in items:
        sku = item.get("sku")
        if not sku or item.get("campaignStatus") != "Ativa":
            continue
        campaigns = item.get("adsCampaigns") or item.get("campaign") or ""
        for campaign in [part.strip() for part in campaigns.split(",") if part.strip()]:
            sku_active_campaigns.setdefault(sku, set()).add(campaign)

    for item in items:
        sku = item.get("sku")
        if not sku or item.get("campaignStatus") == "Ativa":
            continue
        campaigns = sorted(sku_active_campaigns.get(sku, set()))
        if campaigns:
            item["relatedActiveCampaigns"] = ", ".join(campaigns)
            item["campaign"] = item["relatedActiveCampaigns"]
            item["adsCampaigns"] = item["relatedActiveCampaigns"]
            item["campaignStatus"] = "Ativa por SKU"


def abc_label(cumulative_share):
    if cumulative_share <= 0.80:
        return "A"
    if cumulative_share <= 0.95:
        return "B"
    return "C"


def apply_abc(items, field_name, target_name):
    ranked = sorted(items, key=lambda item: item.get(field_name, 0) or 0, reverse=True)
    total = sum(item.get(field_name, 0) or 0 for item in ranked)
    cumulative = 0
    for item in ranked:
        cumulative += item.get(field_name, 0) or 0
        item[target_name] = abc_label(cumulative / total) if total else "C"


def read_treated_sales(sales_file):
    sales_rows = read_sheet(sales_file, "Planilha2")
    sales = {}
    for row_number, row in sales_rows:
        if row_number < 2:
            continue
        code = text(row.get(1))
        if not code or not code.startswith("MLB"):
            continue
        item = {
            "sku": "",
            "code": code,
            "title": text(row.get(2)),
            "lastSaleDate": "",
            "lastSaleSort": 0,
            "lastSaleDay": 0,
            "firstSaleDay": 0,
            "lastPrice": 0,
            "avgSalePrice": 0,
            "avgDailyUnits": 0,
            "daysSinceLastSale": 0,
            "avgGapDays": 0,
            "priceAboveAverage": False,
            "salesPaceAlert": False,
            "possibleCatalog": False,
            "units": number(row.get(3)),
            "unitsShare": number(row.get(4)),
            "productRevenue": number(row.get(5)),
            "revenueShare": number(row.get(6)),
            "indirectRevenue": number(row.get(7)),
            "totalRevenue": number(row.get(8)),
            "investment": number(row.get(9)),
            "tacos": number(row.get(10)),
            "roas": number(row.get(11)),
            "campaign": text(row.get(12)) or "Inativo",
        }
        sales[code] = item
    return sales


def read_raw_sales(sales_file, *, date_from=None, date_to=None, audit=None):
    sales_rows = read_sheet(sales_file, "Vendas BR")
    header = {}
    for row_number, row in sales_rows:
        if row_number == 6:
            for col, value in row.items():
                label = text(value)
                if label and label not in header:
                    header[label] = col
            break

    date_header = "Data de venda" if "Data de venda" in header else "Data da venda"
    required = (
        "# de anúncio", "SKU", date_header, "Unidades",
        "Receita por produtos (BRL)", "Título do anúncio",
        "Preço unitário de venda do anúncio (BRL)",
    )
    for label in required:
        if label not in header:
            raise ValueError(f"Coluna obrigatoria ausente em Vendas BR: {label}.")
    code_col = header["# de anúncio"]
    sku_col = header["SKU"]
    date_col = header[date_header]
    units_col = header["Unidades"]
    revenue_col = header["Receita por produtos (BRL)"]
    title_col = header["Título do anúncio"]
    unit_price_col = header["Preço unitário de venda do anúncio (BRL)"]
    start = datetime.fromisoformat(date_from).date() if date_from else None
    cutoff = datetime.fromisoformat(date_to).date() if date_to else None
    excluded_before = 0
    excluded_after = 0
    unallocated_revenue = 0.0
    unallocated_revenue_rows = 0
    rows_without_revenue = 0
    first_observed = None
    last_observed = None

    sales = {}
    report_last_day = 0
    for row_number, row in sales_rows:
        if row_number < 7:
            continue
        code = text(row.get(code_col))
        if not code or not code.startswith("MLB"):
            extra_revenue = reported_nonnegative(row.get(revenue_col))
            if extra_revenue and (date_from or date_to):
                extra_date = parse_ml_datetime(text(row.get(date_col)))
                if extra_date is None:
                    raise ValueError(f"Data da receita sem MLB nao reconhecida na linha {row_number} de Vendas BR.")
                if (start is None or extra_date.date() >= start) and (cutoff is None or extra_date.date() <= cutoff):
                    unallocated_revenue += extra_revenue
                    unallocated_revenue_rows += 1
            continue
        units = reported_nonnegative(row.get(units_col))
        unit_price = number(row.get(unit_price_col))
        product_revenue = reported_nonnegative(row.get(revenue_col))
        if units is None:
            raise ValueError(f"Unidades ausentes/invalidas na linha {row_number} de Vendas BR.")
        sale_date = text(row.get(date_col))
        sale_sort = parse_ml_date(sale_date)
        sale_dt = parse_ml_datetime(sale_date)
        if (start or cutoff) and sale_dt is None:
            raise ValueError(f"Data da venda nao reconhecida na linha {row_number} de Vendas BR.")
        if start and sale_dt.date() < start:
            excluded_before += 1
            continue
        if cutoff and sale_dt.date() > cutoff:
            excluded_after += 1
            continue
        if product_revenue is None:
            rows_without_revenue += 1
        if sale_dt:
            observed = sale_dt.date()
            first_observed = observed if first_observed is None else min(first_observed, observed)
            last_observed = observed if last_observed is None else max(last_observed, observed)
        sale_day = sale_dt.toordinal() if sale_dt else 0
        if sale_day:
            report_last_day = max(report_last_day, sale_day)
        item = sales.setdefault(code, {
            "sku": text(row.get(sku_col)),
            "sourceSkus": set(),
            "code": code,
            "title": text(row.get(title_col)),
            "lastSaleDate": "",
            "lastSaleSort": 0,
            "lastSaleDay": 0,
            "firstSaleDay": 0,
            "lastPrice": 0,
            "avgSalePrice": 0,
            "priceTotal": 0,
            "priceCount": 0,
            "units": 0,
            "unitsShare": 0,
            "productRevenue": 0,
            "salesRevenueComplete": True,
            "revenueShare": 0,
            "indirectRevenue": 0,
            "totalRevenue": 0,
            "investment": 0,
            "tacos": 0,
            "roas": 0,
            "campaign": "Inativo",
        })
        if not item["title"] and text(row.get(title_col)):
            item["title"] = text(row.get(title_col))
        if not item["sku"] and text(row.get(sku_col)):
            item["sku"] = text(row.get(sku_col))
        if text(row.get(sku_col)):
            item["sourceSkus"].add(text(row.get(sku_col)))
        if unit_price and sale_sort >= item.get("lastSaleSort", 0):
            item["lastSaleDate"] = sale_date
            item["lastSaleSort"] = sale_sort
            item["lastSaleDay"] = sale_day
            item["lastPrice"] = unit_price
        if sale_day:
            item["firstSaleDay"] = sale_day if not item.get("firstSaleDay") else min(item["firstSaleDay"], sale_day)
        if unit_price:
            item["priceTotal"] += unit_price
            item["priceCount"] += 1
        item["units"] += units
        item["salesRevenueComplete"] &= product_revenue is not None
        item["productRevenue"] += product_revenue or 0

    total_units = sum(item["units"] for item in sales.values())
    total_revenue = sum(item["productRevenue"] for item in sales.values())
    for item in sales.values():
        item["sourceSkuCount"] = len(item["sourceSkus"])
        item["skuIsReference"] = item["sourceSkuCount"] > 1
        item["sourceSkus"] = sorted(item["sourceSkus"])
        item["unitsShare"] = item["units"] / total_units if total_units else 0
        item["revenueShare"] = item["productRevenue"] / total_revenue if total_revenue else 0
        item["totalRevenue"] = item["productRevenue"]
        item["salesCoverageComplete"] = item["salesRevenueComplete"]
        item["avgSalePrice"] = item["priceTotal"] / item["priceCount"] if item["priceCount"] else 0
        item["priceAboveAverage"] = bool(item["lastPrice"] and item["avgSalePrice"] and item["lastPrice"] > item["avgSalePrice"] * 1.05)
        active_days = (report_last_day - item["firstSaleDay"] + 1) if report_last_day and item.get("firstSaleDay") else 0
        avg_daily_units = item["units"] / active_days if active_days else 0
        days_since_sale = (report_last_day - item["lastSaleDay"]) if report_last_day and item.get("lastSaleDay") else 0
        avg_gap_days = active_days / item["units"] if active_days and item["units"] else 0
        item["avgDailyUnits"] = avg_daily_units
        item["daysSinceLastSale"] = days_since_sale
        item["avgGapDays"] = avg_gap_days
        item["salesPaceAlert"] = bool(avg_gap_days and days_since_sale >= 2 and days_since_sale > avg_gap_days * 1.5)
    if audit is not None:
        audit.update({
            "excludedBeforeAdsPeriod": excluded_before,
            "excludedAfterAdsPeriod": excluded_after,
            "unallocatedRevenue": unallocated_revenue,
            "unallocatedRevenueRows": unallocated_revenue_rows,
            "salesRowsWithoutRevenue": rows_without_revenue,
            "firstObservedSale": first_observed.isoformat() if first_observed else "",
            "lastObservedSale": last_observed.isoformat() if last_observed else "",
            "multiSkuMlbCount": sum(item["skuIsReference"] for item in sales.values()),
        })
    return sales


def detect_client_name(sales_file):
    rows = read_sheet(sales_file, "Vendas BR") if has_sheet(sales_file, "Vendas BR") else []
    header = {}
    for row_number, row in rows:
        if row_number == 6:
            for col, value in row.items():
                label = text(value)
                if label and label not in header:
                    header[label] = col
            break
    store_col = header.get("Loja oficial")
    if store_col:
        counts = {}
        for row_number, row in rows:
            if row_number < 7:
                continue
            value = text(row.get(store_col))
            if value:
                counts[value] = counts.get(value, 0) + 1
        if counts:
            candidate, _ = max(counts.items(), key=lambda item: item[1])
            return candidate
    return ""


def aggregate_by_sku(items):
    grouped = {}
    for item in items:
        sku = item.get("sku") or "(sem SKU)"
        # Um SKU vindo do resumo de vendas por MLB pode ser só a última
        # variação vendida. Não misture outros MLBs nesse suposto SKU.
        group_key = ("mlb", item.get("code")) if item.get("skuIsReference") and item.get("code") else ("sku", sku)
        target = grouped.setdefault(group_key, {
            "sku": sku,
            "skuIsReference": bool(item.get("skuIsReference")),
            "code": "",
            "codes": set(),
            "title": "",
            "campaign": "",
            "campaigns": set(),
            "children": [],
            "family_ids": set(),
            "condition_keys": set(),
            "catalog_product_ids": set(),
            "thumbnailUrl": "",
            "thumbnailCount": 0,
            "thumbnailRevenue": -1,
            "lastSaleDate": "",
            "lastSaleSort": 0,
            "lastSaleDay": 0,
            "firstSaleDay": 0,
            "lastPrice": 0,
            "priceMin": 0,
            "priceMax": 0,
            "priceCount": 0,
            "avgSalePrice": 0,
            "priceTotal": 0,
            "avgDailyUnits": 0,
            "daysSinceLastSale": 0,
            "avgGapDays": 0,
            "priceAboveAverage": False,
            "salesPaceAlert": False,
            "possibleCatalog": False,
            "orders": 0,
            "units": 0,
            "productRevenue": 0,
            "totalRevenue": 0,
            "adsRevenue": 0,
            "adsDirectRevenue": 0,
            "adsIndirectRevenue": 0,
            "organicRevenue": 0,
            "tacosBaseRevenue": 0,
            "investment": 0,
            "impressions": 0,
            "clicks": 0,
            "adsSales": 0,
            "tacos": 0,
            "roas": 0,
            "ctr": 0,
            "cvr": 0,
            "cpc": 0,
            "avgAdsOrder": 0,
            "maxCpc": 0,
            "cvrClass": "Sem conversao",
            "adsCtrSourceComplete": True,
            "adsCvrSourceComplete": True,
            "action": "",
            "reason": "",
            "salesCoverageComplete": True,
        })
        if item.get("code"):
            target["codes"].add(item["code"])
        target["children"].append(item)
        target["skuIsReference"] = target["skuIsReference"] or bool(item.get("skuIsReference"))
        if item.get("campaign") and item["campaign"] != "Inativo":
            target["campaigns"].add(item["campaign"])
        if item.get("adsCampaigns") and item["adsCampaigns"] != item.get("campaign"):
            target["campaigns"].add(item["adsCampaigns"])
        if item.get("userProductId"):
            target["condition_keys"].add(item["userProductId"])
        if item.get("familyId"):
            target["family_ids"].add(item["familyId"])
        if item.get("catalogProductId"):
            target["catalog_product_ids"].add(item["catalogProductId"])
        if item.get("thumbnailUrl"):
            target["thumbnailCount"] += 1
            if (item.get("totalRevenue", 0) or 0) > target["thumbnailRevenue"]:
                target["thumbnailUrl"] = item["thumbnailUrl"]
                target["thumbnailRevenue"] = item.get("totalRevenue", 0) or 0
        if not target["title"] and item.get("title"):
            target["title"] = item["title"]
        if item.get("lastPrice"):
            price = item.get("lastPrice", 0) or 0
            target["priceMin"] = price if not target["priceMin"] else min(target["priceMin"], price)
            target["priceMax"] = max(target["priceMax"], price)
            target["priceCount"] += 1
            target["priceTotal"] += item.get("avgSalePrice", price) or price
            if item.get("lastSaleSort", 0) >= target.get("lastSaleSort", 0):
                target["lastSaleDate"] = item.get("lastSaleDate", "")
                target["lastSaleSort"] = item.get("lastSaleSort", 0)
                target["lastSaleDay"] = item.get("lastSaleDay", 0)
                target["lastPrice"] = price
        if item.get("firstSaleDay"):
            target["firstSaleDay"] = item["firstSaleDay"] if not target["firstSaleDay"] else min(target["firstSaleDay"], item["firstSaleDay"])
        target["daysSinceLastSale"] = max(target["daysSinceLastSale"], item.get("daysSinceLastSale", 0) or 0)
        target["avgDailyUnits"] += item.get("avgDailyUnits", 0) or 0
        target["priceAboveAverage"] = target["priceAboveAverage"] or item.get("priceAboveAverage", False)
        target["salesPaceAlert"] = target["salesPaceAlert"] or item.get("salesPaceAlert", False)
        target["possibleCatalog"] = target["possibleCatalog"] or item.get("possibleCatalog", False)
        target["orders"] += item.get("orders", 0) or 0
        target["units"] += item.get("units", 0) or 0
        target["productRevenue"] += item.get("productRevenue", 0) or 0
        target["totalRevenue"] += item.get("totalRevenue", 0) or 0
        target["adsRevenue"] += item.get("adsRevenue", 0) or 0
        target["adsDirectRevenue"] += item.get("adsDirectRevenue", 0) or 0
        target["adsIndirectRevenue"] += item.get("adsIndirectRevenue", 0) or 0
        target["organicRevenue"] += item.get("organicRevenue", 0) or 0
        target["tacosBaseRevenue"] += item.get("tacosBaseRevenue", item.get("totalRevenue", 0)) or 0
        target["investment"] += item.get("investment", 0) or 0
        target["impressions"] += item.get("impressions", 0) or 0
        target["clicks"] += item.get("clicks", 0) or 0
        target["adsSales"] += item.get("adsSales", 0) or 0
        target["adsCtrSourceComplete"] &= item.get("adsCtrSourceComplete", True)
        target["adsCvrSourceComplete"] &= item.get("adsCvrSourceComplete", True)
        target["salesCoverageComplete"] = target["salesCoverageComplete"] and item.get("salesCoverageComplete") is not False

    result = []
    for item in grouped.values():
        codes = sorted(item.pop("codes"))
        campaigns = sorted(item.pop("campaigns"))
        family_ids = sorted(item.pop("family_ids"))
        condition_keys = sorted(item.pop("condition_keys"))
        catalog_product_ids = sorted(item.pop("catalog_product_ids"))
        item.pop("thumbnailRevenue", None)
        item["allCodes"] = ", ".join(codes)
        item["possibleCatalog"] = item.get("possibleCatalog", False) or len(codes) > 1
        item["allCampaigns"] = ", ".join(campaigns)
        item["code"] = ", ".join(codes[:4]) + ("..." if len(codes) > 4 else "")
        item["adCount"] = len(codes)
        item["campaign"] = ", ".join(campaigns[:3]) + ("..." if len(campaigns) > 3 else "")
        item["familyLabel"] = ", ".join(family_ids[:2]) + ("..." if len(family_ids) > 2 else "") if family_ids else "Familia nao informada"
        item["conditionLabel"] = ", ".join(condition_keys[:2]) + ("..." if len(condition_keys) > 2 else "") if condition_keys else "Sem vinculo MLBU"
        item["catalogLabel"] = ", ".join(catalog_product_ids[:2]) + ("..." if len(catalog_product_ids) > 2 else "") if catalog_product_ids else "Sem catalogo identificado"
        item["tacos"] = item["investment"] / item["tacosBaseRevenue"] if item["tacosBaseRevenue"] else 0
        item["roas"] = item["adsRevenue"] / item["investment"] if item["investment"] else 0
        item["adsDependencyRatio"] = item["adsDirectRevenue"] / item["totalRevenue"] if item["totalRevenue"] else 0
        item["outsideAdsRatio"] = item["organicRevenue"] / item["totalRevenue"] if item["totalRevenue"] else 0
        item["ctr"] = item["clicks"] / item["impressions"] if item["impressions"] else 0
        item["cvr"] = item["adsSales"] / item["clicks"] if item["clicks"] else 0
        item["adsCtrAvailable"] = bool(item["adsCtrSourceComplete"] and item["impressions"] > 0)
        item["adsCvrAvailable"] = bool(item["adsCvrSourceComplete"] and item["clicks"] > 0)
        item["cpc"] = item["investment"] / item["clicks"] if item["clicks"] else 0
        item["avgAdsOrder"] = item["adsRevenue"] / item["adsSales"] if item["adsSales"] else (item["totalRevenue"] / item["units"] if item["units"] else 0)
        item["maxCpc"] = item["avgAdsOrder"] * 0.03 * item["cvr"] if item["avgAdsOrder"] and item["cvr"] else 0
        item["avgSalePrice"] = item["priceTotal"] / item["priceCount"] if item["priceCount"] else 0
        item["cvrClass"] = cvr_class(item["cvr"] * 100)
        apply_alerts(item)
        action, reason = decision(item)
        item["action"] = action
        item["reason"] = reason
        result.append(item)
    return result


def aggregate_by_campaign(items):
    campaigns_by_code = {}
    for item in items:
        code = item.get("code") or ""
        campaign = item.get("campaign") or item.get("adsCampaigns") or "(sem campanha)"
        if code:
            campaigns_by_code.setdefault(code, set()).add(campaign)

    grouped = {}
    for item in items:
        campaign = item.get("campaign") or item.get("adsCampaigns") or "(sem campanha)"
        target = grouped.setdefault(campaign, {
            "campaignKey": campaign,
            "campaign": campaign,
            "campaignStatus": "Inativo",
            "sku": "",
            "code": "",
            "skus": set(),
            "codes": set(),
            "family_ids": set(),
            "condition_keys": set(),
            "catalog_product_ids": set(),
            "thumbnailUrl": "",
            "thumbnailCount": 0,
            "children": [],
            "orders": 0,
            "units": 0,
            "productRevenue": 0,
            "totalRevenue": 0,
            "adsRevenue": 0,
            "adsDirectRevenue": 0,
            "adsIndirectRevenue": 0,
            "organicRevenue": 0,
            "tacosBaseRevenue": 0,
            "investment": 0,
            "impressions": 0,
            "clicks": 0,
            "adsSales": 0,
            "adsCtrSourceComplete": True,
            "adsCvrSourceComplete": True,
            "possibleCatalog": False,
            "salesCoverageComplete": True,
            "campaignRevenueAmbiguous": False,
        })
        target["children"].append(copy.deepcopy(item))
        if item.get("sku"):
            target["skus"].add(item["sku"])
        if item.get("code"):
            target["codes"].add(item["code"])
            if len(campaigns_by_code.get(item["code"], set())) > 1:
                target["campaignRevenueAmbiguous"] = True
        if item.get("userProductId"):
            target["condition_keys"].add(item["userProductId"])
        if item.get("familyId"):
            target["family_ids"].add(item["familyId"])
        if item.get("catalogProductId"):
            target["catalog_product_ids"].add(item["catalogProductId"])
        if item.get("thumbnailUrl"):
            target["thumbnailCount"] += 1
        if item.get("campaignStatus") == "Ativa":
            target["campaignStatus"] = "Ativa"
        target["possibleCatalog"] = target["possibleCatalog"] or bool(item.get("possibleCatalog"))
        target["salesCoverageComplete"] = target["salesCoverageComplete"] and item.get("salesCoverageComplete") is not False
        target["adsCtrSourceComplete"] &= item.get("adsCtrSourceComplete", True)
        target["adsCvrSourceComplete"] &= item.get("adsCvrSourceComplete", True)
        for field in (
            "orders", "units", "productRevenue", "totalRevenue", "adsRevenue", "adsDirectRevenue",
            "adsIndirectRevenue", "organicRevenue", "tacosBaseRevenue", "investment",
            "impressions", "clicks", "adsSales",
        ):
            target[field] += item.get(field, 0) or 0

    result = []
    for item in grouped.values():
        item["children"].sort(key=lambda row: (-(row.get("investment", 0) or 0), -(row.get("totalRevenue", 0) or 0)))
        item["skus"] = sorted(item["skus"])
        item["codes"] = sorted(item["codes"])
        family_ids = sorted(item.pop("family_ids"))
        condition_keys = sorted(item.pop("condition_keys"))
        catalog_product_ids = sorted(item.pop("catalog_product_ids"))
        item["skuCount"] = len(item["skus"])
        item["adCount"] = len(item["codes"])
        item["sku"] = ", ".join(item["skus"][:3]) + ("..." if len(item["skus"]) > 3 else "") if item["skus"] else "(sem SKU)"
        item["code"] = ", ".join(item["codes"][:4]) + ("..." if len(item["codes"]) > 4 else "")
        item["allCodes"] = ", ".join(item["codes"])
        item["allSkus"] = ", ".join(item["skus"])
        item["familyLabel"] = ", ".join(family_ids[:2]) + ("..." if len(family_ids) > 2 else "") if family_ids else "Familia nao informada"
        item["conditionLabel"] = ", ".join(condition_keys[:2]) + ("..." if len(condition_keys) > 2 else "") if condition_keys else "Sem vinculo MLBU"
        item["catalogLabel"] = ", ".join(catalog_product_ids[:2]) + ("..." if len(catalog_product_ids) > 2 else "") if catalog_product_ids else "Sem catalogo identificado"
        item["title"] = f"{item['skuCount']} SKU(s), {item['adCount']} anuncio(s)"
        item["tacos"] = item["investment"] / item["tacosBaseRevenue"] if item["tacosBaseRevenue"] else 0
        item["roas"] = item["adsRevenue"] / item["investment"] if item["investment"] else 0
        item["adsDependencyRatio"] = item["adsDirectRevenue"] / item["totalRevenue"] if item["totalRevenue"] else 0
        item["outsideAdsRatio"] = item["organicRevenue"] / item["totalRevenue"] if item["totalRevenue"] else 0
        item["ctr"] = item["clicks"] / item["impressions"] if item["impressions"] else 0
        item["cvr"] = item["adsSales"] / item["clicks"] if item["clicks"] else 0
        item["adsCtrAvailable"] = bool(item["adsCtrSourceComplete"] and item["impressions"] > 0)
        item["adsCvrAvailable"] = bool(item["adsCvrSourceComplete"] and item["clicks"] > 0)
        item["cpc"] = item["investment"] / item["clicks"] if item["clicks"] else 0
        item["avgAdsOrder"] = item["adsRevenue"] / item["adsSales"] if item["adsSales"] else 0
        item["maxCpc"] = item["avgAdsOrder"] * TACOS_TARGET * item["cvr"] if item["avgAdsOrder"] and item["cvr"] else 0
        item["topInvestmentLabel"] = ""
        top = max(item["children"], key=lambda row: row.get("investment", 0) or 0, default=None)
        if top:
            item["topInvestmentLabel"] = f"{top.get('sku') or '(sem SKU)'} - {top.get('code') or ''}".strip(" -")
            item["thumbnailUrl"] = top.get("thumbnailUrl") or ""
        item["adsNoSalesCount"] = len([
            row for row in item["children"]
            if (row.get("investment", 0) or 0) > 0 and (row.get("adsRevenue", 0) or 0) <= 0
        ])
        apply_alerts(item)
        if item["campaignRevenueAmbiguous"]:
            item["confidence"] = "hipotese"
            item["validationPoints"] = list(dict.fromkeys([
                "o mesmo MLB aparece em mais de uma campanha; o faturamento comercial nao pode ser atribuido a uma campanha com seguranca",
                *item.get("validationPoints", []),
            ]))
        item["action"], item["reason"] = decision(item)
        result.append(item)
    return result


def build_data(sales_file=SALES_FILE, ads_file=ADS_FILE):
    ads_sheet = find_sheet_name(ads_file, "Relatório Anúncios patrocinados", contains=("relat", "patrocin"))
    client_name = detect_client_name(sales_file)
    ads_rows = read_sheet(ads_file, ads_sheet)
    validate_ads_columns(ads_rows)
    ads_period = detect_ads_period(ads_rows)
    if not ads_period["dateFrom"] or not ads_period["dateTo"]:
        raise ValueError("Periodo do relatorio Ads nao reconhecido; nao e seguro comparar os arquivos.")
    validate_ads_period_rows(ads_rows, ads_period)
    offline_import = {}
    if has_sheet(sales_file, "Planilha2"):
        sales = read_treated_sales(sales_file)
        sales_source = "tratada"
    else:
        find_sheet_name(sales_file, "Vendas BR")
        sales = read_raw_sales(sales_file, date_from=ads_period["dateFrom"], date_to=ads_period["dateTo"], audit=offline_import)
        sales_source = "virgem"

    ads_rows, ads_deduplication = deduplicate_ads_rows(ads_rows)
    ads = {}
    for row_number, row in ads_rows:
        if row_number < 3:
            continue
        code = text(row.get(5))
        if not code or not code.startswith("MLB"):
            continue
        target = ads.setdefault(code, {
            "code": code,
            "title": text(row.get(4)),
            "campaigns": set(),
            "activeCampaigns": set(),
            "status": set(),
            "impressions": 0,
            "clicks": 0,
            "adsRevenue": 0,
            "adsDirectRevenue": 0,
            "adsIndirectRevenue": 0,
            "investment": 0,
            "adsSales": 0,
            "adsCtrSourceComplete": True,
            "adsCvrSourceComplete": True,
        })
        campaign_name = text(row.get(3))
        status_name = text(row.get(6))
        if campaign_name:
            target["campaigns"].add(campaign_name)
            if is_active_status(status_name):
                target["activeCampaigns"].add(campaign_name)
        if status_name:
            target["status"].add(status_name)
        impressions = reported_nonnegative(row.get(7))
        clicks = reported_nonnegative(row.get(8))
        ads_sales = reported_nonnegative(row.get(18))
        target["adsCtrSourceComplete"] &= impressions is not None and clicks is not None
        target["adsCvrSourceComplete"] &= clicks is not None and ads_sales is not None
        target["impressions"] += impressions or 0
        target["clicks"] += clicks or 0
        target["adsSales"] += ads_sales or 0
        for column, field in ((12, "adsRevenue"), (19, "adsDirectRevenue"), (20, "adsIndirectRevenue"), (13, "investment")):
            value = reported_nonnegative(row.get(column))
            if value is None:
                raise ValueError(f"Coluna {column} ausente/invalida na linha {row_number} do relatorio Ads; valores financeiros indisponiveis.")
            target[field] += value

    items = []
    for code, item in sales.items():
        ad = ads.get(code, {})
        item = dict(item)
        ads_direct_revenue = ad.get("adsDirectRevenue", 0) or 0
        ads_indirect_revenue = ad.get("adsIndirectRevenue", 0) or 0
        ads_total_revenue = ads_direct_revenue + ads_indirect_revenue
        if ads_total_revenue <= 0:
            ads_total_revenue = ad.get("adsRevenue", item["indirectRevenue"]) or 0
        item["adsDirectRevenue"] = ads_direct_revenue
        item["adsIndirectRevenue"] = ads_indirect_revenue
        item["adsRevenue"] = ads_total_revenue
        item["adsInvestmentRaw"] = ad.get("investment", item["investment"])
        item["indirectRevenue"] = item.get("indirectRevenue", 0)
        item["totalRevenue"] = item["productRevenue"]
        item["investment"] = ad.get("investment", item["investment"])
        item["organicRevenue"] = max(0, (item["totalRevenue"] or 0) - (item["adsDirectRevenue"] or 0))
        item["tacosBaseRevenue"] = (item["organicRevenue"] or 0) + (item["adsDirectRevenue"] or 0) + (item["adsIndirectRevenue"] or 0)
        item["tacos"] = item["investment"] / item["tacosBaseRevenue"] if item["tacosBaseRevenue"] else 0
        item["roas"] = item["adsRevenue"] / item["investment"] if item["investment"] else 0
        item["revenueOutsideAds"] = item["organicRevenue"]
        item["adsDependencyRatio"] = ((item["adsDirectRevenue"] or 0) / item["totalRevenue"]) if item["totalRevenue"] else 0
        item["outsideAdsRatio"] = (item["organicRevenue"] / item["totalRevenue"]) if item["totalRevenue"] else 0
        item["adsAttributedRatio"] = ((item["adsRevenue"] or 0) / item["totalRevenue"]) if item["totalRevenue"] else 0
        item["impressions"] = ad.get("impressions", 0)
        item["clicks"] = ad.get("clicks", 0)
        item["adsSales"] = ad.get("adsSales", 0)
        item["adsCtrSourceComplete"] = ad.get("adsCtrSourceComplete", True)
        item["adsCvrSourceComplete"] = ad.get("adsCvrSourceComplete", True)
        item["adsCtrAvailable"] = bool(ad and item["adsCtrSourceComplete"] and item["impressions"] > 0)
        item["adsCvrAvailable"] = bool(ad and item["adsCvrSourceComplete"] and item["clicks"] > 0)
        item["ctr"] = item["clicks"] / item["impressions"] if item["impressions"] else 0
        item["cvr"] = item["adsSales"] / item["clicks"] if item["clicks"] else 0
        item["cpc"] = item["investment"] / item["clicks"] if item["clicks"] else 0
        item["avgAdsOrder"] = item["adsRevenue"] / item["adsSales"] if item["adsSales"] else (item["totalRevenue"] / item["units"] if item["units"] else 0)
        item["maxCpc"] = item["avgAdsOrder"] * 0.03 * item["cvr"] if item["avgAdsOrder"] and item["cvr"] else 0
        item["cvrClass"] = cvr_class(item["cvr"] * 100)
        active_campaigns = sorted(ad.get("activeCampaigns", []))
        all_campaigns = sorted(ad.get("campaigns", []))
        item["adsCampaigns"] = ", ".join(active_campaigns or all_campaigns) or item["campaign"]
        if active_campaigns:
            item["campaign"] = item["adsCampaigns"]
            item["campaignStatus"] = "Ativa"
        elif all_campaigns:
            item["campaign"] = item["adsCampaigns"]
            item["campaignStatus"] = "Sem campanha ativa"
        else:
            item["campaignStatus"] = "Inativo"
        apply_alerts(item)
        action, reason = decision(item)
        item["action"] = action
        item["reason"] = reason
        items.append(item)

    sales_codes = set(sales)
    ads_only = []
    for code, ad in ads.items():
        if ad["investment"] > 0 and code not in sales_codes:
            ads_only_indirect = ad.get("adsIndirectRevenue", 0) or 0
            ads_only.append({
                "sku": "",
                "code": code,
                "title": ad["title"],
                "lastSaleDate": "",
                "lastSaleSort": 0,
                "lastPrice": 0,
                "units": 0,
                "productRevenue": 0,
                "indirectRevenue": 0,
                "totalRevenue": 0,
                "investment": ad["investment"],
                "tacos": ad["investment"] / ads_only_indirect if ads_only_indirect else 0,
                "roas": 0,
                "adsDirectRevenue": ad.get("adsDirectRevenue", 0) or 0,
                "adsIndirectRevenue": ad.get("adsIndirectRevenue", 0) or 0,
                "organicRevenue": 0,
                "tacosBaseRevenue": ads_only_indirect,
                "revenueOutsideAds": 0,
                "adsDependencyRatio": 0,
                "outsideAdsRatio": 0,
                "adsAttributedRatio": 0,
                "campaign": ", ".join(sorted(ad["campaigns"])),
                "campaignStatus": "Ativa" if ad.get("activeCampaigns") else "Sem campanha ativa",
                "adsRevenue": ((ad.get("adsDirectRevenue", 0) or 0) + (ad.get("adsIndirectRevenue", 0) or 0)) or ad["adsRevenue"],
                "impressions": ad["impressions"],
                "clicks": ad["clicks"],
                "adsSales": ad["adsSales"],
                "adsCtrSourceComplete": ad["adsCtrSourceComplete"],
                "adsCvrSourceComplete": ad["adsCvrSourceComplete"],
                "adsCtrAvailable": bool(ad["adsCtrSourceComplete"] and ad["impressions"] > 0),
                "adsCvrAvailable": bool(ad["adsCvrSourceComplete"] and ad["clicks"] > 0),
                "salesCoverageComplete": False,
                "ctr": ad["clicks"] / ad["impressions"] if ad["impressions"] else 0,
                "cvr": ad["adsSales"] / ad["clicks"] if ad["clicks"] else 0,
                "cpc": ad["investment"] / ad["clicks"] if ad["clicks"] else 0,
                "avgAdsOrder": ad["adsRevenue"] / ad["adsSales"] if ad["adsSales"] else 0,
                "maxCpc": (ad["adsRevenue"] / ad["adsSales"] * 0.03 * (ad["adsSales"] / ad["clicks"])) if ad["adsSales"] and ad["clicks"] else 0,
                "cvrClass": cvr_class((ad["adsSales"] / ad["clicks"] * 100) if ad["clicks"] else 0),
                "possibleCatalog": False,
                "action": "Investigar urgente",
                "reason": "Investiu em ADS, mas nao apareceu no consolidado de vendas.",
            })
            apply_alerts(ads_only[-1])

    all_decision_items = items + ads_only
    low_ctr_ads = sorted(
        (item for item in all_decision_items
         if item.get("adsCtrAvailable") and item["impressions"] >= 1000 and item["ctr"] < 0.03),
        key=lambda item: (item["ctr"], -item["impressions"]),
    )
    offline_diagnostics = {
        "lowCtrAds": low_ctr_ads,
        "unavailableCtrAds": sum(1 for item in all_decision_items if item.get("investment", 0) > 0 and not item.get("adsCtrAvailable")),
        "source": "Impressões e cliques patrocinados do XLSX Ads; vendas importadas do XLSX Vendas BR na mesma janela.",
        "salesCoverageProven": False,
    }
    mark_possible_catalog(all_decision_items)
    mark_condition_context(all_decision_items)
    apply_sku_campaign_context(all_decision_items)
    for item in all_decision_items:
        apply_alerts(item)
        action, reason = decision(item)
        item["action"] = action
        item["reason"] = reason
    sku_ads = aggregate_by_sku(all_decision_items)
    campaign_ads = aggregate_by_campaign(all_decision_items)
    apply_abc(all_decision_items, "totalRevenue", "abcCode")
    apply_abc(sku_ads, "totalRevenue", "abcSku")
    apply_abc(campaign_ads, "totalRevenue", "abcCampaign")
    sku_abc = {
        ("mlb", item["code"]) if item.get("skuIsReference") else ("sku", item["sku"]): item["abcSku"]
        for item in sku_ads
    }
    for item in all_decision_items:
        key = ("mlb", item["code"]) if item.get("skuIsReference") else ("sku", item.get("sku") or "(sem SKU)")
        item["abcSku"] = sku_abc.get(key, "C")
    finalizados_sem_sku = [item for item in all_decision_items if not item.get("sku")]
    decision_items = [item for item in all_decision_items if item.get("sku")]
    total_revenue = sum(item["totalRevenue"] for item in items)
    total_investment = sum(item["investment"] for item in all_decision_items)
    total_ads_revenue = sum(item.get("adsRevenue", 0) for item in all_decision_items)
    total_ads_direct_revenue = sum(item.get("adsDirectRevenue", 0) for item in items)
    total_organic_revenue = max(0, total_revenue - total_ads_direct_revenue)
    total_tacos_base_revenue = total_revenue
    total_clicks = sum(item.get("clicks", 0) for item in all_decision_items)
    total_ads_sales = sum(item.get("adsSales", 0) for item in all_decision_items)
    kpis = {
        "clientName": client_name,
        "salesSource": sales_source,
        "products": len(items),
        "units": sum(item["units"] for item in items),
        "revenue": total_revenue,
        "adsRevenue": total_ads_revenue,
        "adsDirectRevenue": total_ads_direct_revenue,
        "organicRevenue": total_organic_revenue,
        "tacosBaseRevenue": total_tacos_base_revenue,
        "investment": total_investment,
        "investmentNoAdsSales": sum(item["investment"] for item in all_decision_items if item["investment"] > 0 and item.get("adsRevenue", 0) <= 0),
        "cvr": total_ads_sales / total_clicks if total_clicks else 0,
        "tacos": total_investment / total_tacos_base_revenue if total_tacos_base_revenue else 0,
        "roas": total_ads_revenue / total_investment if total_investment else 0,
        "adsNoSales": len([item for item in all_decision_items if item["investment"] > 0 and item.get("adsRevenue", 0) <= 0]),
        "adsOnlyNoTotalSales": len(ads_only),
        "tacosHigh": len([item for item in items if item["investment"] > 0 and item["tacos"] > 0.03]),
        "salesNoAds": len([item for item in items if item["units"] > 0 and item["investment"] == 0]),
    }
    return {
        "kpis": kpis,
        "offlineDiagnostics": offline_diagnostics,
        "meta": {
            "period": ads_period,
            "adsDeduplication": ads_deduplication,
            "offlineImport": offline_import,
        },
        "items": sorted(all_decision_items, key=lambda item: (
            0 if not item.get("sku") else
            1 if item["action"] == "Investigar urgente" else
            2 if item["action"] == "Pausar ou revisar" else
            3 if item["action"] == "Otimizar" else
            4 if item["action"] == "Oportunidade" else 5,
            -item["investment"],
            -item["totalRevenue"],
        )),
        "decisionItems": sorted(decision_items, key=lambda item: (
            0 if item["action"] == "Investigar urgente" else
            1 if item["action"] == "Pausar ou revisar" else
            2 if item["action"] == "Otimizar" else
            3 if item["action"] == "Oportunidade" else 4,
            -item["investment"],
            -item["totalRevenue"],
        )),
        "adsNoSales": sorted(
            [item for item in all_decision_items if item["investment"] > 0 and item.get("adsRevenue", 0) <= 0],
            key=lambda item: -item["investment"],
        ),
        "highTacos": sorted(
            [item for item in items if item["investment"] > 0 and item["tacos"] > 0.03],
            key=lambda item: -item["tacos"],
        ),
        "salesNoAds": sorted(
            [item for item in items if item["units"] > 0 and item["investment"] == 0],
            key=lambda item: -item["totalRevenue"],
        ),
        "skuAds": sorted(
            sku_ads,
            key=lambda item: (-item["investment"], -item["totalRevenue"]),
        ),
        "campaignAds": sorted(
            campaign_ads,
            key=lambda item: (-item["investment"], -item["totalRevenue"]),
        ),
        "adsByProduct": sorted(
            decision_items,
            key=lambda item: ((item.get("sku") or "zzz"), -item.get("investment", 0), -item.get("totalRevenue", 0)),
        ),
        "finishedNoSku": sorted(
            finalizados_sem_sku,
            key=lambda item: (-item.get("investment", 0), item.get("code", "")),
        ),
    }


def anonymize_dashboard_data(data):
    """Returns an in-memory, presentation-only copy safe for the Admin Demo mode.

    Financial values and dates are preserved.  Every presentation identifier is
    replaced consistently in the copied payload, and image URLs are removed so
    a browser cannot request a real product image before any CSS can hide it.
    """
    # ``onlineBeta.latest`` can contain a large raw cache.  It is unnecessary
    # in a presentation and must not be copied before being removed.
    source = dict(data)
    source["onlineBeta"] = {"enabled": False, "demo": True}
    demo = copy.deepcopy(source)
    sku_map = {}
    code_map = {}
    title_map = {}
    campaign_map = {}
    family_map = {}
    variation_map = {}
    account_map = {}

    def mapped(mapping, value, prefix):
        value = text(value)
        if not value or value == "(sem SKU)":
            return value
        if value not in mapping:
            mapping[value] = f"{prefix} {len(mapping) + 1:03d}"
        return mapping[value]

    def mapped_list(value, mapping, prefix):
        parts = [part.strip() for part in text(value).split(",") if part.strip()]
        if not parts:
            return text(value)
        return ", ".join(mapped(mapping, part.rstrip("."), prefix) for part in parts)

    identifier_keys = {
        "code", "allCodes", "all_codes", "itemId", "item_id", "detailId", "detail_id",
        "catalogProductId", "catalog_product_id",
    }
    sku_keys = {"sku"}
    title_keys = {"title", "topInvestmentLabel"}
    campaign_keys = {"campaign", "adsCampaigns", "allCampaigns", "relatedActiveCampaigns"}
    family_keys = {"familyId", "familyName", "family_id", "family_name"}
    variation_keys = {
        "parentId", "parent_id", "userProductId", "user_product_id", "userProductName",
        "user_product_name", "conditionLabel", "condition_label", "catalogLabel", "catalog_label",
    }
    account_keys = {
        "client", "clientId", "client_id", "advertiserId", "advertiser_id", "sellerId",
        "seller_id", "nickname", "official_store", "officialStore", "ml_user_id", "mlUserId",
    }

    def scrub(value, key=""):
        if key == 'listingObservation':
            return {}
        if isinstance(value, dict):
            return {child_key: scrub(child_value, child_key) for child_key, child_value in value.items()}
        if isinstance(value, list):
            return [scrub(child, key) for child in value]
        key_lower = str(key).lower()
        if "thumbnail" in key_lower or "picture" in key_lower or "image" in key_lower or key_lower.endswith("url") or key_lower == "permalink":
            return ""
        if key in account_keys:
            return mapped(account_map, value, "Conta demonstracao")
        if key in sku_keys:
            return mapped(sku_map, value, "SKU DEMO")
        if key in identifier_keys:
            return mapped_list(value, code_map, "ANUNCIO DEMO")
        if key in title_keys:
            return mapped(title_map, value, "Produto demonstracao")
        if key in campaign_keys:
            return mapped_list(value, campaign_map, "Campanha demo")
        if key in family_keys:
            return mapped(family_map, value, "Familia demo")
        if key in variation_keys:
            return mapped(variation_map, value, "Variacao demo")
        return value

    demo = scrub(demo)
    demo.setdefault("kpis", {})["clientName"] = "Cliente demonstracao"
    # The compact browser payload previously retained reconciliation metadata.
    # It is not required for a presentation and may contain raw seller context.
    demo["onlineBeta"] = {"enabled": False, "demo": True}
    demo.setdefault("meta", {})["demoMode"] = {"enabled": True}
    return demo


GROUP_CHILDREN_EXPAND_JS = """
function expandGroupChildren(data) {
  // Filhos de SKU/Campanha chegam como referência ao anúncio da tabela + campos diferentes.
  const items = Array.isArray(data.items) ? data.items : [];
  for (const key of ['skuAds', 'campaignAds']) {
    for (const group of (Array.isArray(data[key]) ? data[key] : [])) {
      if (!group || !Array.isArray(group.children)) continue;
      group.children = group.children.map(child => {
        if (!child || !Array.isArray(child.$base)) return child;
        const [i, j] = child.$base;
        const source = j === undefined ? items[i] : (items[i] && Array.isArray(items[i].children) ? items[i].children[j] : undefined);
        if (!source) throw new Error('referencia de anuncio invalida em ' + key);
        const rebuilt = JSON.parse(JSON.stringify(source));
        Object.assign(rebuilt, child.$set || {});
        for (const name of (child.$del || [])) delete rebuilt[name];
        return rebuilt;
      });
    }
  }
  return data;
}
"""


def _dedupe_group_children(data: dict) -> dict:
    """Filhos de skuAds/campaignAds viram {$base, $set, $del} apontando para o anúncio da tabela.

    Lonas (07/10/2026): os 2.050 filhos de cada agrupamento eram cópias dos anúncios da
    tabela (~14 MB) com poucos campos diferentes (campanha, orçamento, alertas).
    ``expandGroupChildren`` (mesmo arquivo) remonta cada filho idêntico no navegador.
    """
    items = data.get("items") if isinstance(data.get("items"), list) else []
    paths = {}
    for i, item in enumerate(items):
        if isinstance(item, dict) and item.get("code"):
            paths.setdefault(item["code"], (i,))
        for j, child in enumerate((item or {}).get("children") or []):
            if isinstance(child, dict) and child.get("code"):
                paths.setdefault(child["code"], (i, j))
    out = dict(data)
    for key in ("skuAds", "campaignAds"):
        if not isinstance(data.get(key), list):
            continue
        groups = []
        for group in data[key]:
            if not isinstance(group, dict) or not isinstance(group.get("children"), list):
                groups.append(group)
                continue
            children = []
            for child in group["children"]:
                path = paths.get(child.get("code")) if isinstance(child, dict) else None
                if path is None:
                    children.append(child)
                    continue
                base = items[path[0]] if len(path) == 1 else items[path[0]]["children"][path[1]]
                encoded = {"$base": list(path)}
                changed = {k: v for k, v in child.items() if k not in base or base[k] != v}
                removed = [k for k in base if k not in child]
                if changed:
                    encoded["$set"] = changed
                if removed:
                    encoded["$del"] = removed
                children.append(encoded)
            groups.append({**group, "children": children})
        out[key] = groups
    return out


def _compact_dashboard_transport(data):
    """Remove copias derivaveis antes de embutir o dashboard no HTML.

    O builder usa as listas completas no servidor para calcular KPIs, mas o
    navegador consegue reconstruir os filtros a partir de ``items``. Manter as
    mesmas linhas em cinco listas e ainda anexar o snapshot bruto multiplicava
    o JSON de contas grandes e derrubava a instancia de 512 MB durante dumps.
    """
    transport = dict(data)
    for key in ("decisionItems", "adsNoSales", "highTacos", "salesNoAds", "adsByProduct", "finishedNoSku"):
        transport.pop(key, None)
    # Group children repeat the same potentially large daily histories. Ship
    # each identical history once and restore references before rendering.
    candidates = {}
    for index, item in enumerate(data.get('items', [])):
        candidates.setdefault((item.get('code'), item.get('campaignId'), item.get('sku')), []).append(index)
    for group_key in ('skuAds', 'campaignAds'):
        if not isinstance(data.get(group_key), list): continue
        groups = []
        for group in data[group_key]:
            children = []
            for child in group.get('children', []):
                indexes = candidates.get((child.get('code'), child.get('campaignId'), child.get('sku')), [])
                matching = next((i for i in indexes if child.get('dailySeries') is not None
                                 and child['dailySeries'] == data['items'][i].get('dailySeries')), None)
                if matching is not None:
                    child = dict(child)
                    child.pop('dailySeries')
                    child['dailySeriesItemIndex'] = matching
                children.append(child)
            groups.append({**group, 'children': children})
        transport[group_key] = groups

    online_beta = transport.get("onlineBeta")
    if isinstance(online_beta, dict):
        online_beta = dict(online_beta)
        latest = online_beta.pop("latest", None)
        if isinstance(latest, dict):
            latest_meta = latest.get("latest") if isinstance(latest.get("latest"), dict) else {}
            ads = latest.get("ads") if isinstance(latest.get("ads"), dict) else {}
            sales = latest.get("sales") if isinstance(latest.get("sales"), dict) else {}
            ads_items = ads.get("items") if isinstance(ads.get("items"), list) else []
            sales_items = sales.get("items") if isinstance(sales.get("items"), dict) else {}
            online_beta["cacheSummary"] = {
                "updatedAt": latest_meta.get("updated_at") or latest.get("updated_at") or "",
                "adsItems": ads.get("items_total") if ads.get("items_total") is not None else len(ads_items),
                "salesItems": sales.get("items_cached") if sales.get("items_cached") is not None else len(sales_items),
            }
        transport["onlineBeta"] = online_beta
    return transport


def render_dashboard(data):
    payload = json.dumps(_compact_dashboard_transport(data), ensure_ascii=False)
    logo_uri = logo_data_uri()
    client_name = data.get("kpis", {}).get("clientName") or ""
    title_suffix = f" - {html.escape(client_name)}" if client_name else ""
    online_mode = ((data.get("meta") or {}).get("onlineMode") or {})
    demo_mode = ((data.get("meta") or {}).get("demoMode") or {})
    demo_notice = """
    <section class="demo-mode-notice" role="status"><strong>MODO DEMO ATIVO</strong><span>Dados comerciais anonimizados somente nesta visualização.</span><a href="/admin">Voltar ao Admin para desativar</a></section>
    """ if demo_mode.get("enabled") else ""
    online_notice = html.escape(str(online_mode.get("notice") or ""))
    offline_import = ((data.get("meta") or {}).get("offlineImport") or {})
    offline_period = ((data.get("meta") or {}).get("period") or {})
    offline_notice = ""
    offline_context_option = "" if online_mode else '<option value="lowCtrAds">CTR Ads abaixo de 3% (1.000+ impressões)</option>'
    if not online_mode and offline_period.get("dateFrom") and offline_period.get("dateTo"):
        date_range = f"{offline_period['dateFrom']} a {offline_period['dateTo']}"
        ignored_before = int(offline_import.get("excludedBeforeAdsPeriod") or 0)
        ignored = int(offline_import.get("excludedAfterAdsPeriod") or 0)
        unavailable_ctr = int((data.get("offlineDiagnostics") or {}).get("unavailableCtrAds") or 0)
        unattributed_rows = int(offline_import.get("unallocatedRevenueRows") or 0)
        missing_revenue_rows = int(offline_import.get("salesRowsWithoutRevenue") or 0)
        offline_notice = (
            f"Modo offline · janela aplicada aos dois arquivos: {date_range}. "
            f"Vendas anteriores a essa janela ignoradas: {ignored_before}. "
            f"Vendas após o fim dessa janela ignoradas: {ignored}. "
            f"CTR Ads indisponível em {unavailable_ctr} anúncio(s) com gasto quando impressões/cliques não estão comprovados. "
            f"Receita em {unattributed_rows} linha(s) sem MLB e {missing_revenue_rows} linha(s) de anúncio sem receita informada são mostradas como lacuna, não distribuídas por estimativa. "
            "Os XLSX não comprovam cobertura diária de vendas; ausência de linha não é venda zero certificada. "
            "Visitas orgânicas, fotos e famílias não são inferidas; não há atualização ao vivo."
        )
        offline_notice = html.escape(offline_notice)
    online_period = online_mode.get("onlinePeriod") or {}
    period_mode = str(online_period.get("mode") or "30d")
    period_month = html.escape(str(online_period.get("month") or ""))
    period_from = html.escape(str(online_period.get("dateFrom") or ""))
    period_to = html.escape(str(online_period.get("dateTo") or ""))
    period_compare = str(online_period.get("compareMode") or "none")
    period_warning = html.escape(str(online_period.get("warning") or ""))
    period_labels = {
        "today": "Hoje",
        "yesterday": "Ontem",
        "7d": "Ultimos 7 dias",
        "15d": "Ultimos 15 dias",
        "30d": "Ultimos 30 dias",
        "month": "Por mes",
        "custom": "Personalizado",
    }
    compare_labels = {
        "none": "Nao comparar",
        "previous": "Periodo anterior",
        "previous_month": "Mesmo periodo do mes anterior",
        "previous_year": "Mesmo periodo do ano anterior",
    }
    period_label = html.escape(period_labels.get(period_mode, "Periodo selecionado"))
    compare_label = html.escape(compare_labels.get(period_compare, "Nao comparar"))

    def period_option(value, label):
        selected = " selected" if period_mode == value else ""
        return f'<option value="{value}"{selected}>{label}</option>'

    def compare_option(value, label):
        selected = " selected" if period_compare == value else ""
        return f'<option value="{value}"{selected}>{label}</option>'

    online_period_filter = ""
    if online_mode.get("enabled"):
        online_period_filter = f"""
    <details class="card period-picker">
      <summary>
        <span><strong>Periodo:</strong> {period_label} <span class="period-summary-meta">{period_from} a {period_to}</span></span>
        <span class="period-summary-meta">Comparacao: {compare_label}</span>
      </summary>
      <div class="period-popover">
      <form class="period-form" method="get" action="/online" data-online-period-form>
        <input type="hidden" name="confirmed" value="1">
        <label>Periodo<select name="period" data-online-period>{period_option('today', 'Hoje')}{period_option('yesterday', 'Ontem')}{period_option('7d', 'Ultimos 7 dias')}{period_option('15d', 'Ultimos 15 dias')}{period_option('30d', 'Ultimos 30 dias')}{period_option('month', 'Por mes')}{period_option('custom', 'Personalizado')}</select></label>
        <div class="field-group" id="period-month-field" hidden>
          <label>Mes<input type="month" name="month" value="{period_month}"></label>
        </div>
        <div class="field-group" id="period-custom-fields" hidden>
          <label>Data inicial<input type="date" name="date_from" value="{period_from}"></label>
          <label>Data final<input type="date" name="date_to" value="{period_to}"></label>
        </div>
        <label>Comparar com<select name="compare">{compare_option('none', 'Nao comparar')}{compare_option('previous', 'Periodo anterior')}{compare_option('previous_month', 'Mesmo periodo do mes anterior')}{compare_option('previous_year', 'Mesmo periodo do ano anterior')}</select></label>
        <button class="primary-action" type="submit">Aplicar periodo</button>
      </form>
      <p class="note">Hoje usa dados parciais. Os demais periodos fecham em ontem. Para comparar, escolha uma opcao e aplique novamente.</p>
        {f'<div class="period-warning">{period_warning}</div>' if period_warning else ''}
      </div>
    </details>
    <script>
    (() => {{
      const form = document.querySelector('[data-online-period-form]');
      const select = document.querySelector('[data-online-period]');
      const month = document.getElementById('period-month-field');
      const custom = document.getElementById('period-custom-fields');
      if (!form || !select) return;
      const sync = () => {{
        if (month) month.hidden = select.value !== 'month';
        if (custom) custom.hidden = select.value !== 'custom';
      }};
      select.addEventListener('change', () => {{
        sync();
        if (select.value !== 'month' && select.value !== 'custom') form.submit();
      }});
      sync();
    }})();
    </script>
    """
    account_daily_chart = ""
    if online_mode.get("enabled"):
        account_daily_chart = """
    <section class="card daily-chart-card account-daily-chart-card" data-account-daily-chart data-daily-chart data-chart-key="account">
      <div class="chart-head">
        <div><h3>Desempenho diário da conta</h3><div class="chart-summary">Selecione uma metrica para visualizar.</div><div class="period-chart-comparison"></div></div>
        <div class="chart-metric-tabs" role="group" aria-label="Metrica do grafico da conta">
          <button class="chart-metric-button" type="button" data-chart-metric="revenue">Faturamento</button>
          <button class="chart-metric-button" type="button" data-chart-metric="adsRevenue">Receita Ads</button>
          <button class="chart-metric-button" type="button" data-chart-metric="investment">Investimento</button>
          <button class="chart-metric-button" type="button" data-chart-metric="roas">ROAS</button>
          <button class="chart-metric-button" type="button" data-chart-metric="tacos">TACOS</button>
          <button class="chart-metric-button" type="button" data-chart-metric="units">Unidades</button>
          <button class="chart-metric-button" type="button" data-chart-metric="orders">Pedidos</button>
          <button class="chart-metric-button" type="button" data-chart-metric="price">Preco medio</button>
          <button class="chart-metric-button" type="button" data-chart-metric="visits">Visitas</button>
          <button class="chart-metric-button" type="button" data-chart-metric="cancelledOrders">Cancelamentos</button>
        </div>
      </div>
      <div class="chart-stage"><div class="chart-canvas"></div><div class="chart-tooltip"></div></div>
      <p class="note">Consolidacao diaria de todos os anuncios e produtos no periodo selecionado.</p>
    </section>
    """
    return f"""<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Dashboard ADS Mercado Livre{title_suffix}</title>
  <style>
    :root {{
      --bg:#f5f7fb; --card:#fff; --ink:#101828; --muted:#667085; --line:#d9e1ec;
      --blue:#155eef; --green:#07883f; --red:#d92d20; --orange:#b54708; --navy:#102033;
    }}
    * {{ box-sizing:border-box; }}
    html, body {{ min-height:100%; }}
    body {{ margin:0; background:var(--bg); color:var(--ink); font:14px/1.45 Arial, sans-serif; overflow-y:auto; overflow-x:hidden; max-width:100vw; }}
    header {{ position:relative; z-index:5; background:rgba(255,255,255,.96); border-bottom:1px solid var(--line); padding:14px 28px; }}
    .topbar {{ display:flex; align-items:center; justify-content:space-between; gap:18px; }}
    .brand {{ display:flex; align-items:center; gap:14px; min-width:0; }}
    .brand-logo {{ width:58px; height:58px; object-fit:contain; flex:0 0 auto; }}
    h1 {{ margin:0; font-size:22px; }}
    .sub {{ color:var(--muted); margin-top:4px; }}
    main {{ width:min(1500px, calc(100vw - 28px)); margin:0 auto; padding:14px 0 28px; }}
    .kpis {{ display:grid; grid-template-columns:repeat(6,minmax(150px,1fr)); gap:10px; margin-bottom:12px; flex:0 0 auto; }}
    .card {{ background:var(--card); border:1px solid var(--line); border-radius:10px; padding:14px; box-shadow:0 4px 14px rgba(16,24,40,.04); min-width:0; overflow:hidden; }}
    .kpi small {{ color:var(--muted); display:block; font-weight:700; text-transform:uppercase; letter-spacing:.04em; }}
    .kpi strong {{ display:block; font-size:22px; margin-top:6px; }}
    .kpi .kpi-secondary {{ display:block; margin-top:8px; color:var(--muted); font-size:12px; line-height:1.4; }}
    .kpi.danger {{ border-color:#fecdca; }}
    .kpi.good {{ border-color:#abefc6; }}
    .grid {{ display:grid; grid-template-columns:1fr 1fr; gap:16px; }}
    h2 {{ font-size:17px; margin:0 0 12px; }}
    table {{ width:100%; border-collapse:separate; border-spacing:0 10px; background:#fff; border:1px solid var(--line); border-radius:10px; overflow:visible; }}
    th,td {{ padding:8px 10px; border-bottom:1px solid var(--line); text-align:left; vertical-align:top; }}
    thead th {{ position:sticky; top:0; z-index:4; box-shadow:0 2px 0 var(--line); }}
    th {{ background:#f0f4f8; color:#52637a; font-size:12px; text-transform:uppercase; letter-spacing:.04em; }}
    tbody tr.main-row td {{ border-top:1px solid var(--line); background:#fff; }}
    tbody tr.main-row td:first-child {{ border-left:1px solid var(--line); border-top-left-radius:10px; }}
    tbody tr.main-row td:last-child {{ border-right:1px solid var(--line); border-top-right-radius:10px; }}
    tbody.product-group {{ outline:2px solid #84adff; outline-offset:-2px; background:#f8fbff; }}
    tbody.product-group tr td:first-child {{ border-left:1px solid #84adff; }}
    tbody.product-group tr td:last-child {{ border-right:1px solid #84adff; }}
    tbody.product-group tr.product-parent-row td {{ background:#eaf2ff; border-top:2px solid #5b8def; font-weight:700; }}
    tbody.product-group tr.product-child-row td {{ background:#fff; }}
    tbody.product-group tr.product-group-note td {{ background:#f5f8ff; border-bottom:2px solid #84adff; color:#344054; }}
    tbody.product-group tr.family-parent-row td {{ background:#eaf2ff; border-top-color:#5b8def; }}
    tbody.product-group.variation-group {{ outline-color:#e0b653; background:#fffdf6; }}
    tbody.product-group.variation-group tr td:first-child {{ border-left-color:#e0b653; }}
    tbody.product-group.variation-group tr td:last-child {{ border-right-color:#e0b653; }}
    tbody.product-group tr.variation-parent-row td {{ background:#fff8e5; border-top-color:#dca72c; }}
    tbody.product-group.variation-group tr.product-group-note td {{ background:#fff9e8; border-bottom-color:#e0b653; }}
    tbody.product-group.sku-group {{ outline-color:#72c994; background:#f3fcf6; }}
    tbody.product-group.sku-group tr td:first-child {{ border-left-color:#72c994; }}
    tbody.product-group.sku-group tr td:last-child {{ border-right-color:#72c994; }}
    tbody.product-group.sku-group tr.sku-parent-row td {{ background:#eafaf0; border-top-color:#2eaa61; }}
    tbody.product-group.sku-group tr.product-group-note td {{ background:#f3fcf6; border-bottom-color:#72c994; }}
    tbody.product-group tr.product-parent-row td:first-child {{ border-top-left-radius:8px; }}
    tbody.product-group tr.product-parent-row td:last-child {{ border-top-right-radius:8px; }}
    tbody.product-group tr.product-group-note td:first-child {{ border-bottom-left-radius:8px; }}
    tbody.product-group tr.product-group-note td:last-child {{ border-bottom-right-radius:8px; }}
    td.num, th.num {{ text-align:right; white-space:nowrap; }}
    .code {{ font-weight:700; }}
    .title {{ color:#344054; max-width:100%; }}
    .text-cell, .title, .decision-text {{ white-space:normal; overflow-wrap:anywhere; word-break:normal; }}
    .pill {{ display:inline-block; padding:4px 8px; border-radius:999px; font-weight:700; font-size:12px; }}
    .Investigar {{ background:#fff1f3; color:#c01048; }}
    .Pausar {{ background:#fef3f2; color:#b42318; }}
    .Otimizar {{ background:#fff7ed; color:#b54708; }}
    .Oportunidade {{ background:#eff8ff; color:#175cd3; }}
    .Manter {{ background:#ecfdf3; color:#067647; }}
    .ManterEscalar {{ background:#ecfdf3; color:#067647; }}
    .abc {{ display:inline-block; min-width:26px; text-align:center; padding:3px 7px; border-radius:6px; font-weight:800; }}
    .abcA {{ background:#dcfae6; color:#067647; }}
    .abcB {{ background:#fef7c3; color:#93370d; }}
    .abcC {{ background:#fee4e2; color:#b42318; }}
    .top-actions {{ display:flex; gap:10px; align-items:center; flex-wrap:wrap; }}
    .primary-action {{ background:var(--navy); color:#fff; border-color:var(--navy); white-space:nowrap; }}
    .secondary-action {{ color:var(--navy); background:#fff; border:1px solid var(--line); padding:9px 12px; border-radius:8px; font-weight:800; text-decoration:none; white-space:nowrap; }}
    .page-nav {{ position:sticky; top:var(--admin-impersonation-banner-height, 0px); display:flex; gap:8px; align-items:center; margin:0 0 12px; padding:10px 0; background:rgba(244,247,251,.96); box-shadow:0 8px 14px -14px rgba(16,32,51,.55); backdrop-filter:blur(8px); z-index:30; }}
    .page-tab {{ background:#fff; border-color:var(--line); color:#344054; }}
    .page-tab.active {{ background:var(--navy); color:#fff; border-color:var(--navy); }}
    .view {{ display:none; }}
    .view.active {{ display:block; }}
    .finance-layout {{ display:grid; gap:14px; }}
    .finance-config {{ border:1px solid var(--line); border-radius:10px; padding:14px; background:#f8fbff; }}
    .finance-config h3 {{ margin:0 0 5px; }}
    .finance-grid {{ display:grid; grid-template-columns:repeat(4,minmax(170px,1fr)); gap:10px; margin-top:12px; }}
    .finance-field {{ display:flex; flex-direction:column; gap:5px; font-size:12px; font-weight:800; color:#475467; }}
    .finance-field[hidden] {{ display:none !important; }}
    .finance-field input, .finance-field select, .finance-search {{ min-width:0; width:100%; padding:9px 10px; border:1px solid var(--line); border-radius:8px; background:#fff; color:#101828; }}
    .finance-sku-toolbar {{ display:flex; justify-content:space-between; align-items:end; gap:12px; flex-wrap:wrap; margin:14px 0 10px; }}
    .finance-sku-toolbar .finance-field {{ flex:1 1 320px; }}
    .finance-table-wrap {{ max-height:52vh; overflow:auto; border:1px solid var(--line); border-radius:10px; }}
    .finance-table {{ width:100%; min-width:760px; border-collapse:collapse; }}
    .finance-table th {{ position:sticky; top:0; z-index:1; background:#eef3f9; }}
    .finance-table input {{ width:130px; padding:7px 8px; border:1px solid var(--line); border-radius:7px; text-align:right; }}
    .finance-status {{ min-height:18px; margin-top:8px; font-weight:700; }}
    .finance-status.error {{ color:#b42318; }}
    .finance-status.success {{ color:#067647; }}
    .finance-table .secondary-action {{ padding:7px 10px; cursor:pointer; }}
    .finance-profile-badge {{ display:inline-block; padding:4px 7px; border-radius:999px; background:#f2f4f7; color:#475467; font-size:11px; font-weight:800; white-space:nowrap; }}
    .finance-profile-badge.complete {{ background:#ecfdf3; color:#067647; }}
    .finance-modal-backdrop {{ position:fixed; inset:0; z-index:90; display:none; align-items:center; justify-content:center; padding:24px; background:rgba(16,24,40,.62); }}
    .finance-modal-backdrop.open {{ display:flex; }}
    .finance-modal-shell {{ width:min(1040px,96vw); max-height:92vh; display:flex; flex-direction:column; overflow:hidden; border-radius:14px; background:#fff; box-shadow:0 24px 70px rgba(16,24,40,.32); }}
    .finance-modal-head {{ display:flex; justify-content:space-between; align-items:flex-start; gap:14px; padding:16px 18px; border-bottom:1px solid var(--line); }}
    .finance-modal-head h2 {{ margin:0 0 3px; }}
    .finance-modal-head button {{ width:38px; height:38px; border:1px solid var(--line); border-radius:10px; background:#fff; font-size:24px; cursor:pointer; }}
    .finance-modal-body {{ overflow:auto; padding:18px; }}
    .finance-modal-actions {{ display:flex; justify-content:flex-end; gap:9px; padding:13px 18px; border-top:1px solid var(--line); background:#f8fafc; }}
    .abc-panel {{ margin:0; }}
    .abc-head {{ display:flex; justify-content:space-between; gap:16px; align-items:flex-start; flex-wrap:wrap; margin-bottom:10px; }}
    .abc-controls {{ display:flex; gap:8px; flex-wrap:wrap; align-items:center; }}
    .abc-summary {{ display:grid; grid-template-columns:repeat(3,minmax(150px,1fr)); gap:10px; margin-bottom:10px; }}
    .abc-bucket {{ border:1px solid var(--line); border-radius:8px; padding:10px; background:#fbfcfe; }}
    .abc-bucket strong {{ display:block; font-size:18px; margin-bottom:3px; }}
    .bar {{ height:8px; background:#e9eef5; border-radius:999px; overflow:hidden; margin-top:6px; }}
    .bar span {{ display:block; height:100%; background:var(--blue); border-radius:999px; }}
    .version-tag {{ color:#667085; font-size:11px; font-weight:800; text-transform:uppercase; letter-spacing:.04em; margin-top:2px; }}
    .table-card {{ margin-top:0; overflow:hidden; }}
    .table-card-head {{ display:flex; align-items:center; justify-content:space-between; gap:12px; flex-wrap:wrap; margin-bottom:12px; }}
    .table-card-head h2 {{ margin:0; }}
    .table-display-controls {{ display:flex; align-items:center; gap:6px; flex-wrap:wrap; }}
    .table-display-controls .muted {{ font-weight:700; }}
    .table-zoom-value {{ min-width:48px; text-align:center; font-weight:800; color:#344054; }}
    .table-help {{ display:flex; justify-content:space-between; gap:18px; align-items:flex-start; margin-top:14px; padding:14px; border:1px solid #d7e3f7; border-radius:10px; background:#f8fbff; }}
    .table-help strong {{ display:block; margin-bottom:4px; }}
    .table-help p {{ margin:0; color:#52637a; }}
    .table-help-side {{ display:flex; align-items:center; gap:10px; flex-wrap:wrap; justify-content:flex-end; text-align:right; }}
    .whatsapp-support {{ position:fixed; right:22px; bottom:22px; z-index:40; display:flex; align-items:center; gap:9px; padding:11px 14px; border-radius:999px; background:#25d366; color:#fff; font-weight:800; text-decoration:none; box-shadow:0 8px 24px rgba(16,24,40,.22); }}
    .whatsapp-support:hover {{ background:#1fb95a; transform:translateY(-1px); }}
    .whatsapp-support svg {{ width:24px; height:24px; flex:0 0 auto; fill:currentColor; }}
    .scroll-frame {{ height:56vh; min-height:330px; max-height:560px; width:100%; max-width:100%; overflow:auto; border:1px solid var(--line); border-radius:10px; background:#fff; overscroll-behavior:contain; }}
    .scroll-frame table {{ border:0; border-radius:0; margin:0; }}
    .ops-table {{ width:1420px; table-layout:fixed; }}
    #table .ops-table {{ width:1610px; }}
    .abc-table {{ width:1280px; table-layout:fixed; }}
    .scroll-frame thead th {{ top:0; }}
    .muted {{ color:var(--muted); font-size:12px; }}
    .trend {{ margin-top:3px; font-size:11px; font-weight:800; line-height:1.35; white-space:normal; min-width:172px; }}
    .trend-up {{ color:#067647; }}
    .trend-down {{ color:#b42318; }}
    .trend-nd {{ color:#475467; }}
    .metrics-7d {{ min-width:190px; }}
    .listing-offer-under-title {{ display:grid; gap:3px; margin-top:8px; max-width:260px; white-space:normal; overflow-wrap:anywhere; }}
    .metrics-7d[data-metrics-tip] {{ cursor:help; border-radius:5px; }}
    .metrics-7d[data-metrics-tip]:focus-visible {{ outline:2px solid #2563eb; outline-offset:3px; }}
    .metric-change {{ font-weight:700; white-space:nowrap; }}
    .metric-change.trend-up {{ color:#00a650; }}
    .metric-change.trend-down {{ color:#e53945; }}
    .metrics-float {{ position:fixed; z-index:10000; width:320px; max-width:calc(100vw - 24px); box-sizing:border-box; padding:16px; border:1px solid #e5e7eb; border-radius:9px; background:#fff; color:#253044; box-shadow:0 5px 22px #10182830; font:13px/1.5 Arial,sans-serif; pointer-events:none; }}
    .metrics-float[hidden] {{ display:none; }}
    .metrics-float strong {{ display:block; margin-bottom:8px; font-size:13px; }}
    .metrics-float-period {{ color:#667085; font-size:11px; margin-bottom:8px; }}
    .metrics-float-grid {{ display:grid; grid-template-columns:1fr auto auto; gap:5px 16px; align-items:center; }}
    .metrics-float-grid .muted {{ color:#667085; font-size:11px; }}
    .metrics-float-note {{ margin-top:10px; color:#667085; font-size:11px; }}
    .metrics-float.promotion-margin-float {{ width:292px; background:#3d3054; border-color:#3d3054; color:#fff; box-shadow:0 8px 24px #10182850; }}
    .promotion-margin-float .promotion-margin-line {{ display:flex; justify-content:space-between; gap:16px; line-height:1.3; }}
    .promotion-margin-float .promotion-margin-total {{ margin-top:8px; padding-top:8px; border-top:1px solid #ffffff55; font-weight:800; }}
    .promotion-margin-float .promotion-margin-note {{ margin-top:9px; padding-top:8px; border-top:1px dashed #ffffff55; font-size:11px; line-height:1.3; }}
    .promotion-margin-float .promotion-margin-missing {{ color:#e7dcf4; }}
    .copyline {{ display:flex; align-items:center; gap:6px; flex-wrap:wrap; }}
    .copybtn {{ border:1px solid var(--line); background:#f8fafc; color:#344054; width:24px; height:24px; padding:0; border-radius:6px; font-size:13px; line-height:1; cursor:pointer; }}
    .copybtn:hover {{ background:#eef4ff; border-color:#b2ccff; }}
    .decision-row td {{ background:#fbfcfe; padding-top:8px; padding-bottom:10px; border-left:1px solid var(--line); border-right:1px solid var(--line); border-bottom:1px solid var(--line); border-bottom-left-radius:10px; border-bottom-right-radius:10px; }}
    .decision-wrap {{ display:grid; grid-template-columns:80px minmax(0,1fr); gap:8px; align-items:start; }}
    .decision-text {{ color:var(--muted); line-height:1.45; }}
    .decision-text b {{ color:#52637a; }}
    .toolbar {{ display:flex; gap:10px; align-items:center; justify-content:space-between; margin:10px 0; }}
    .toolbar-left {{ display:flex; gap:10px; align-items:flex-end; flex-wrap:wrap; }}
    .control-block {{ display:flex; flex-direction:column; gap:5px; }}
    .control-block > label {{ color:var(--muted); font-size:12px; font-weight:800; text-transform:uppercase; letter-spacing:.04em; }}
    .segmented {{ display:flex; gap:0; }}
    .segmented button {{ border-radius:0; min-width:84px; }}
    .segmented button:first-child {{ border-radius:8px 0 0 8px; }}
    .segmented button:last-child {{ border-radius:0 8px 8px 0; }}
    .context-control {{ display:flex; gap:8px; align-items:center; flex-wrap:wrap; }}
    .context-control label {{ color:var(--muted); font-size:12px; font-weight:800; text-transform:uppercase; letter-spacing:.04em; }}
    select {{ border:1px solid var(--line); background:#fff; color:var(--ink); padding:9px 36px 9px 12px; border-radius:8px; font-weight:700; min-width:260px; }}
    .tabs {{ display:flex; gap:8px; flex-wrap:wrap; }}
    button {{ border:1px solid var(--line); background:#fff; padding:9px 12px; border-radius:8px; font-weight:700; cursor:pointer; }}
    button.active {{ background:var(--navy); color:#fff; }}
    .sortbtn {{ border:0; background:transparent; padding:0; border-radius:0; color:#52637a; font:inherit; font-weight:800; text-transform:uppercase; letter-spacing:.04em; }}
    .sortbtn:hover {{ color:var(--navy); text-decoration:underline; }}
    input {{ width:280px; border:1px solid var(--line); border-radius:8px; padding:10px 12px; }}
    .note {{ color:var(--muted); font-size:13px; margin-top:8px; }}
    .beta-grid {{ display:grid; grid-template-columns:repeat(4,minmax(180px,1fr)); gap:10px; margin-bottom:12px; }}
    .status-ok {{ color:var(--green); font-weight:800; }}
    .status-warn {{ color:var(--orange); font-weight:800; }}
    .status-bad {{ color:var(--red); font-weight:800; }}
    .price-above-avg {{ color:var(--orange); font-weight:800; }}
    .online-notice {{ margin:0 0 12px; padding:12px 14px; border:1px solid #fecdca; border-radius:10px; background:#fff7ed; color:#7a271a; font-weight:700; }}
    .decision-wrap {{ grid-template-columns:minmax(0,1fr) auto; align-items:center; }}
    .decision-summary-main, .decision-summary-side {{ display:flex; gap:8px; align-items:center; flex-wrap:wrap; }}
    .decision-teaser {{ color:var(--muted); }}
    .summary-chip {{ display:inline-block; padding:4px 8px; border-radius:999px; background:#f2f4f7; color:#344054; font-size:12px; font-weight:800; }}
    .product-thumbnail {{ position:relative; width:52px; height:52px; border:1px solid var(--line); border-radius:8px; overflow:hidden; background:#f8fafc; display:flex; align-items:center; justify-content:center; color:#98a2b3; font-size:9px; font-weight:800; text-align:center; line-height:1.1; }}
    .product-thumbnail img {{ width:100%; height:100%; display:block; object-fit:contain; background:#fff; }}
    .product-thumbnail-count {{ position:absolute; right:2px; bottom:2px; min-width:20px; padding:2px 4px; border-radius:999px; background:rgba(16,32,51,.9); color:#fff; font-size:9px; line-height:1.2; }}
    .product-image-control {{ display:flex; flex-direction:column; align-items:center; gap:5px; }}
    .hierarchy-toggle {{ width:26px; height:22px; padding:0; border-radius:6px; border:1px solid #98a2b3; background:#fff; color:#102033; font-size:16px; line-height:18px; font-weight:900; }}
    .hierarchy-toggle:hover {{ background:#eef4ff; border-color:#5b8def; }}
    .aggregate-reading-row td {{ background:#f8fbff; border-left:1px solid #84adff; border-right:1px solid #84adff; }}
    tr.variation-parent-row + .aggregate-reading-row td {{ background:#fffdf6; border-left-color:#e0b653; border-right-color:#e0b653; }}
    .detail-row td {{ background:#fbfcfe; border:1px solid var(--line); border-top:0; }}
    .detail-grid {{ display:grid; grid-template-columns:repeat(3,minmax(260px,1fr)); gap:12px; }}
    .detail-block {{ border:1px solid var(--line); border-radius:8px; padding:12px; background:#fff; }}
    .detail-block h3 {{ font-size:14px; margin:0 0 8px; }}
    .detail-block ul {{ margin:0; padding-left:18px; }}
    .detail-block li {{ margin:4px 0; }}
    .detail-block-wide {{ grid-column:1/-1; }}
    .listing-facts {{ display:grid; grid-template-columns:repeat(4,minmax(150px,1fr)); gap:8px; }}
    .listing-fact {{ border:1px solid var(--line); border-radius:8px; padding:9px; background:#f8fafc; }}
    body.detail-modal-open {{ overflow:hidden; }}
    .detail-modal-backdrop {{ position:fixed; inset:0; z-index:70; display:none; align-items:center; justify-content:center; padding:24px; background:rgba(16,24,40,.58); backdrop-filter:blur(2px); }}
    .detail-modal-backdrop.open {{ display:flex; }}
    .detail-modal-shell {{ width:min(1480px,96vw); height:min(900px,92vh); display:grid; grid-template-rows:auto auto minmax(0,1fr); overflow:hidden; border:1px solid #b8c8df; border-radius:16px; background:#f5f7fb; box-shadow:0 24px 70px rgba(16,24,40,.34); }}
    .detail-modal-head {{ display:flex; align-items:center; justify-content:space-between; gap:18px; min-width:0; padding:16px 20px; border-bottom:1px solid var(--line); background:#fff; }}
    .detail-modal-identity {{ display:flex; align-items:center; gap:12px; min-width:0; }}
    .detail-modal-identity .product-thumbnail {{ flex:0 0 52px; }}
    .detail-modal-title {{ min-width:0; }}
    .detail-modal-title h2 {{ margin:0 0 3px; font-size:18px; white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }}
    .detail-modal-title p {{ margin:0; color:var(--muted); font-size:12px; }}
    .detail-modal-close {{ flex:0 0 auto; width:38px; height:38px; padding:0; border-radius:10px; font-size:22px; line-height:1; }}
    .detail-modal-tabs {{ position:relative; z-index:2; display:grid; grid-auto-flow:column; grid-auto-columns:max-content; align-items:center; gap:6px; min-height:60px; padding:10px 20px; overflow-x:auto; overflow-y:hidden; border-bottom:1px solid var(--line); background:#fff; }}
    .detail-modal-tabs button {{ display:inline-flex; align-items:center; justify-content:center; min-height:38px; line-height:1.2; white-space:nowrap; }}
    .detail-modal-tabs button.active {{ background:#102033; color:#fff; border-color:#102033; }}
    .detail-modal-body {{ position:relative; z-index:1; min-width:0; min-height:0; overflow-x:hidden; overflow-y:auto; overscroll-behavior:contain; padding:18px 20px 28px; }}
    .detail-modal-body .detail-grid {{ grid-template-columns:repeat(3,minmax(260px,1fr)); }}
    .detail-modal-body .detail-block-wide {{ min-width:0; overflow-x:auto; }}
    .detail-modal-body .campaign-child-block {{ min-width:0; }}
    .campaign-child-scroll {{ width:100%; max-width:100%; max-height:min(58vh,560px); overflow:auto; scrollbar-gutter:stable; touch-action:pan-x pan-y; -webkit-overflow-scrolling:touch; border:1px solid var(--line); border-radius:8px; }}
    .detail-modal-body .child-table {{ min-width:1200px; }}
    .campaign-child-scroll .child-table {{ margin:0; }}
    .detail-modal-body .child-table thead th {{ position:static; }}
    .campaign-child-tools {{ display:flex; justify-content:space-between; align-items:center; gap:10px; margin:0 0 10px; }}
    .campaign-child-tools input {{ width:min(330px,100%); min-width:0; }}
    .campaign-child-count {{ color:#667085; font-size:12px; font-weight:700; white-space:nowrap; }}
    .detail-modal-empty {{ padding:24px; border:1px dashed var(--line); border-radius:10px; background:#fff; color:var(--muted); }}
    .listing-fact b {{ display:block; margin-top:3px; color:var(--ink); }}
    .readonly-badge {{ display:inline-block; margin-bottom:8px; padding:4px 8px; border-radius:999px; background:#eef4ff; color:#1849a9; font-size:12px; font-weight:800; }}
    .price-signal {{ border-left:4px solid var(--orange); }}
    .demo-mode-notice {{ display:flex; gap:10px; align-items:center; flex-wrap:wrap; margin:0 0 12px; padding:11px 14px; border:1px solid #f79009; border-radius:10px; background:#fffaeb; color:#7a2e0e; font-size:13px; }}
    .demo-mode-notice strong {{ letter-spacing:.04em; }}
    .demo-mode-notice a {{ color:#7a2e0e; font-weight:800; }}
    .promotion-panel {{ margin-top:12px; padding:12px; border:1px solid #b2ddff; border-radius:10px; background:#f5fbff; }}
    .promotion-panel h4 {{ margin:0 0 8px; font-size:14px; }}
    .promotion-panel-grid {{ display:grid; grid-template-columns:repeat(2,minmax(240px,1fr)); gap:10px; margin-top:10px; }}
    .promotion-scope-list {{ grid-template-columns:1fr; }}
    .promotion-scope-view {{ display:flex; gap:6px; margin:12px 0; }}
    .promotion-scope-view button {{ width:auto; padding:6px 10px; background:#fff; color:var(--ink); border:1px solid var(--line); border-radius:6px; font-size:12px; }}
    .promotion-scope-view button[aria-pressed="true"] {{ background:var(--ink); color:#fff; }}
    .promotion-scope-search {{ display:flex; align-items:flex-end; gap:10px; margin:12px 0 4px; flex-wrap:wrap; }}
    .promotion-scope-search label {{ display:flex; flex:1 1 330px; flex-direction:column; gap:4px; color:var(--muted); font-size:11px; font-weight:800; }}
    .promotion-scope-search input {{ width:100%; min-height:38px; padding:8px 10px; border:1px solid var(--line); border-radius:8px; background:#fff; color:var(--ink); }}
    .promotion-card-grid {{ display:grid; grid-template-columns:repeat(auto-fit,minmax(190px,1fr)); gap:8px; margin-top:8px; }}
    .promotion-campaign-card {{ display:flex; flex-direction:column; gap:3px; padding:10px; border:1px solid var(--line); border-radius:8px; background:var(--soft); }}
    button.promotion-campaign-card {{ width:100%; color:var(--ink); text-align:left; cursor:pointer; }}
    button.promotion-campaign-card[aria-pressed="true"] {{ border-color:#344054; background:#344054; color:#fff; }}
    button.promotion-campaign-card[aria-pressed="true"] .muted {{ color:#e4e7ec; }}
    .promotion-hybrid-sku {{ margin-top:10px; padding-top:8px; border-top:1px solid var(--line); }}
    .promotion-hybrid-sku h6 {{ margin:0 0 6px; font-size:12px; }}
    .promotion-bulk-toolbar {{ display:flex; flex-wrap:wrap; align-items:center; gap:8px; margin:10px 0; padding:9px; border:1px solid var(--line); border-radius:8px; background:var(--soft); }}
    .promotion-bulk-toolbar label {{ display:flex; align-items:center; gap:6px; font-size:12px; font-weight:700; }}
    .promotion-bulk-toolbar select {{ min-height:34px; }}
    .promotion-bulk-toolbar input[type="checkbox"], .promotion-bulk-select {{ appearance:auto; flex:0 0 18px; width:18px; min-width:18px; height:18px; margin:0; padding:0; vertical-align:middle; }}
    .promotion-listing-select {{ display:flex; align-items:center; gap:8px; min-width:0; }}
    .promotion-bulk-summary {{ margin:10px 0; padding:11px; border:1px solid #84adff; border-radius:9px; background:#f5f8ff; }}
    .promotion-recommendation {{ margin:10px 0; padding:12px; border:1px solid #87c99a; border-radius:9px; background:#f2fbf5; }}
    .promotion-recommendation-head {{ display:flex; align-items:flex-start; justify-content:space-between; gap:12px; flex-wrap:wrap; }}
    .promotion-recommendation-stats {{ display:flex; gap:8px; flex-wrap:wrap; margin-top:8px; }}
    .promotion-recommendation-stats span {{ padding:5px 8px; border:1px solid var(--line); border-radius:999px; background:#fff; font-size:11px; }}
    .promotion-bulk-summary-head {{ display:flex; flex-wrap:wrap; justify-content:space-between; gap:8px; margin-bottom:8px; }}
    .promotion-bulk-summary-list {{ display:grid; gap:6px; }}
    .promotion-bulk-summary-row {{ display:grid; grid-template-columns:minmax(150px,1.5fr) minmax(90px,.7fr) minmax(90px,.7fr) minmax(110px,.8fr) auto; align-items:center; gap:8px; padding:8px; border:1px solid var(--line); border-radius:7px; background:#fff; }}
    .promotion-bulk-status {{ font-weight:800; }}
    .promotion-bulk-status.ready {{ color:#067647; }}
    .promotion-bulk-status.error {{ color:#b42318; }}
    .promotion-job-monitor {{ position:fixed; right:18px; bottom:82px; z-index:80; width:min(390px,calc(100vw - 36px)); padding:12px; border:1px solid #84adff; border-radius:11px; background:#fff; box-shadow:0 12px 32px rgba(16,24,40,.18); display:none; }}
    .promotion-job-monitor.visible {{ display:block; }}
    .promotion-job-monitor-head {{ display:flex; justify-content:space-between; gap:10px; align-items:center; }}
    .promotion-job-progress {{ height:8px; margin:9px 0; overflow:hidden; border-radius:999px; background:#e4e7ec; }}
    .promotion-job-progress span {{ display:block; height:100%; background:#155eef; transition:width .25s ease; }}
    .promotion-job-monitor.done .promotion-job-progress span {{ background:#07883f; }}
    .promotion-job-monitor.error .promotion-job-progress span {{ background:#d92d20; }}
    @media (max-width:800px) {{ .promotion-bulk-summary-row {{ grid-template-columns:1fr 1fr; }} }}
    .promotion-scope-list h5 {{ margin:0 0 3px; font-size:14px; }}
    .promotion-listing-identity {{ display:flex; align-items:center; gap:8px; min-width:220px; }}
    .promotion-listing-identity .product-thumbnail {{ flex:0 0 42px; width:42px; height:42px; }}
    .promotion-listing-name, .promotion-listing-sku {{ font-weight:800; color:var(--ink) !important; white-space:normal; }}
    .promotion-listing-campaign {{ margin-top:5px !important; padding-top:5px; border-top:1px dashed #d0d5dd; font-weight:700; color:#475467 !important; }}
    .promotion-inline-actions {{ display:flex; flex-direction:column; align-items:stretch; gap:6px; min-width:0; }}
    .promotion-inline-actions label {{ display:flex; flex-direction:column; gap:3px; min-width:0; font-size:10px; font-weight:700; }}
    .promotion-inline-actions input[type="date"] {{ display:block; width:100%; min-width:0; box-sizing:border-box; }}
    .promotion-inline-actions > button {{ width:100%; white-space:normal; overflow-wrap:normal; }}
    .promotion-action-status {{ display:block; flex-basis:100%; font-size:11px; line-height:1.3; color:#475467; }}
    .promotion-action-error {{ color:#b42318; font-weight:700; }}
    .promotion-action-success {{ color:#027a48; font-weight:700; }}
    .promotion-settings-button {{ width:30px; height:28px; padding:0 !important; border:1px solid #98a2b3; border-radius:5px; color:#344054; background:#fff; font-size:18px !important; line-height:1; cursor:pointer; }}
    .promotion-config-dialog {{ width:min(760px,calc(100vw - 24px)); max-height:calc(100vh - 32px); padding:0; border:0; border-radius:14px; color:var(--ink); box-shadow:0 18px 55px rgba(16,24,40,.25); overflow:auto; }}
    .promotion-config-dialog::backdrop {{ background:rgba(16,24,40,.58); }}
    .promotion-config-head {{ display:flex; justify-content:space-between; align-items:center; padding:17px 22px; border-bottom:1px solid var(--line); }}
    .promotion-config-head h3 {{ margin:0; font-size:18px; }}
    .promotion-config-close {{ width:30px; padding:4px; background:#fff; color:#667085; border:0; font-size:22px; cursor:pointer; }}
    .promotion-config-body {{ padding:20px 24px; }}
    .promotion-config-product {{ display:flex; align-items:center; gap:12px; padding-bottom:16px; border-bottom:1px dashed var(--line); }}
    .promotion-config-product b {{ display:block; }}
    .promotion-config-product .product-thumbnail {{ flex:0 0 48px; width:48px; height:48px; }}
    .promotion-config-campaign {{ padding:16px 0; text-align:center; font-weight:800; color:#667085; }}
    .promotion-config-metrics {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:12px; margin-bottom:18px; text-align:center; }}
    .promotion-config-metrics span, .promotion-config-receipt span {{ display:block; font-size:12px; color:#667085; }}
    .promotion-config-metrics b, .promotion-config-receipt b {{ display:block; margin-top:3px; font-size:18px; }}
    .promotion-config-editor {{ display:flex; align-items:center; justify-content:space-between; gap:20px; border-top:1px solid var(--line); padding:20px 0; }}
    .promotion-config-editor label {{ display:block; font-weight:700; }}
    .promotion-config-editor input {{ display:block; width:160px; margin-top:5px; }}
    .promotion-config-receipt {{ text-align:center; }}
    .promotion-config-note {{ font-size:12px; color:#667085; }}
    .promotion-config-footer {{ display:flex; justify-content:flex-end; gap:8px; padding:15px 22px; border-top:1px solid var(--line); }}
    .promotion-config-footer button {{ width:auto; padding:7px 12px; }}
    .promotion-config-footer .secondary-action {{ background:#fff; color:#b42318; border:1px solid #fda29b; }}
    @media(max-width:600px) {{ .promotion-config-metrics {{ grid-template-columns:1fr; }} .promotion-config-editor {{ align-items:flex-start; flex-direction:column; }} }}
    .promotion-table-wrap {{ margin-top:10px; overflow:auto; border:1px solid var(--line); border-radius:10px; background:#fff; }}
    .promotion-table {{ width:100%; min-width:1500px; table-layout:fixed; border-collapse:collapse; font-size:12px; }}
    .promotion-table th {{ padding:9px 8px; background:#f8fafc; color:#667085; font-size:10px; letter-spacing:.03em; text-align:left; text-transform:uppercase; white-space:normal; }}
    .promotion-table th:nth-child(1) {{ width:23%; }}
    .promotion-table th:nth-child(2), .promotion-table th:nth-child(3) {{ width:5%; }}
    .promotion-table th:nth-child(4), .promotion-table th:nth-child(9) {{ width:5%; }}
    .promotion-table th:nth-child(5), .promotion-table th:nth-child(10) {{ width:8%; }}
    .promotion-table th:nth-child(6) {{ width:14%; }}
    .promotion-table th:nth-child(7) {{ width:12%; }}
    .promotion-table th:nth-child(8) {{ width:8%; }}
    .promotion-table th:nth-child(10) {{ width:15%; }}
    .promotion-table td {{ padding:9px 8px; border-top:1px solid #eaecf0; vertical-align:top; }}
    .promotion-table tr.promotion-best-discount {{ background:#f0fdf4; }}
    .promotion-table tr.promotion-best-subsidy {{ box-shadow:inset 3px 0 0 #12b76a; }}
    .promotion-table tr.promotion-best-payout {{ box-shadow:inset 3px 0 0 #f79009; }}
    .promotion-table td.num {{ text-align:right; white-space:normal; }}
    .promotion-table td, .promotion-table small {{ overflow-wrap:anywhere; }}
    .promotion-table b {{ display:block; color:var(--ink); }}
    .promotion-table small {{ display:block; margin-top:2px; color:var(--muted); }}
    .promotion-margin-value {{ display:inline-block; padding:3px 6px; border-radius:7px; font-weight:800; cursor:help; }}
    .promotion-margin-value.positive {{ background:#ecfdf3; color:#027a48; }}
    .promotion-margin-value.negative {{ background:#fef3f2; color:#b42318; }}
    .promotion-flex-warning {{ display:block; margin-top:4px; padding:3px 5px; border-radius:5px; background:#fff4e5; color:#b54708; font-size:10px; line-height:1.25; font-weight:800; }}
    .promotion-margin-value:focus-visible {{ outline:2px solid #6941c6; outline-offset:2px; }}
    .promotion-status {{ display:inline-block; margin-top:4px; padding:2px 6px; border-radius:999px; background:#ecfdf3; color:#027a48; font-size:10px; font-weight:800; text-transform:uppercase; }}
    .promotion-status.candidate {{ background:#eff8ff; color:#175cd3; }}
    .promotion-rank {{ display:inline-block; margin-top:4px; padding:2px 6px; border-radius:999px; background:#d1fadf; color:#027a48; font-size:10px; font-weight:800; white-space:nowrap; }}
    .promotion-table .promotion-form {{ margin:0; min-width:170px; }}
    .promotion-table .promotion-form input {{ width:104px; }}
    .promotion-table .promotion-form {{ min-width:0; gap:5px; align-items:center; }}
    .promotion-table .promotion-form label {{ font-size:10px; }}
    .promotion-table .promotion-form button, .promotion-table td > button {{ width:auto; min-width:0; padding:5px 8px; border-radius:5px; font-size:11px; font-weight:700; line-height:1.15; white-space:nowrap; }}
    .promotion-table .promotion-form button.secondary-action, .promotion-table td > button.secondary-action {{ background:#fff; color:#b42318; border:1px solid #fda29b; }}
    .promotion-price-editor {{ display:flex; flex-direction:column; gap:4px; align-items:stretch; }}
    .promotion-price-editor span {{ font-size:10px; color:var(--muted); font-weight:800; }}
    .promotion-price-editor input {{ width:112px; max-width:100%; padding:6px 7px; border:1px solid var(--line); border-radius:6px; text-align:right; font-weight:800; }}
    .promotion-price-editor .promotion-target-margin {{ border-color:#84adff; background:#f5f8ff; }}
    .promotion-target-feedback {{ min-height:13px; font-size:10px; line-height:1.25; color:#475467; }}
    .promotion-target-feedback.error {{ color:#b42318; font-weight:700; }}
    .promotion-option {{ padding:10px; border:1px solid var(--line); border-radius:9px; background:#fff; }}
    .promotion-option p {{ margin:5px 0; }}
    .promotion-discount-breakdown {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:6px; margin:9px 0; }}
    .promotion-discount-breakdown > div {{ padding:7px; border-radius:7px; background:#f8fafc; min-width:0; }}
    .promotion-discount-breakdown span {{ display:block; color:var(--muted); font-size:10px; font-weight:800; }}
    .promotion-discount-breakdown b {{ display:block; margin-top:3px; color:var(--ink); font-size:12px; overflow-wrap:anywhere; }}
    .promotion-form {{ display:flex; gap:8px; align-items:flex-end; flex-wrap:wrap; margin-top:8px; }}
    .promotion-form label {{ display:flex; flex-direction:column; gap:4px; color:var(--muted); font-size:11px; font-weight:800; }}
    .promotion-form input {{ width:142px; min-width:0; padding:8px; border:1px solid var(--line); border-radius:8px; }}
    .promotion-form button, .promotion-panel > button {{ padding:9px 12px; border:0; border-radius:8px; background:#102033; color:#fff; font-weight:800; cursor:pointer; }}
    .promotion-form button[disabled], .promotion-panel > button[disabled] {{ opacity:.55; cursor:wait; }}
    .promotion-preview {{ margin-top:10px; padding:11px; border:1px solid #fdb022; border-radius:9px; background:#fffaeb; }}
    .promotion-confirm {{ margin-top:9px; background:#b42318 !important; }}
    .promotion-processing {{ display:flex; align-items:center; gap:9px; padding:10px 12px; border-radius:10px; background:#eef6ff; color:#174a7c; font-weight:700; }}
    .promotion-spinner {{ width:17px; height:17px; border:3px solid #bdd7f0; border-top-color:#174a7c; border-radius:50%; animation:promotion-spin .8s linear infinite; flex:0 0 auto; }}
    @keyframes promotion-spin {{ to {{ transform:rotate(360deg); }} }}
    .promotion-campaign-counts {{ display:flex; flex-wrap:wrap; gap:5px; margin-top:5px; }}
    .promotion-campaign-counts span {{ padding:3px 7px; border-radius:999px; background:#eef3f8; color:#34495e; font-size:11px; font-weight:700; }}
    .promotion-success {{ margin-top:10px; padding:10px; border-radius:8px; background:#ecfdf3; color:#027a48; font-weight:800; }}
    .promotion-error {{ margin-top:10px; padding:10px; border-radius:8px; background:#fef3f2; color:#b42318; font-weight:800; }}
    .daily-chart-card {{ position:relative; overflow:hidden; padding:16px; background:linear-gradient(180deg,#fff 0%,#fbfdff 100%); }}
    .account-daily-chart-card {{ margin:0 0 12px; }}
    .chart-head {{ display:flex; align-items:flex-start; justify-content:space-between; gap:14px; margin-bottom:14px; flex-wrap:wrap; }}
    .chart-head h3 {{ margin-bottom:4px; font-size:16px; }}
    .chart-summary {{ color:var(--muted); font-size:12px; }}
    .chart-metric-tabs {{ display:flex; gap:6px; padding:4px; border:1px solid var(--line); border-radius:11px; background:#f8fafc; flex-wrap:wrap; }}
    .chart-metric-button {{ border:0; padding:7px 11px; border-radius:8px; background:transparent; color:#475467; font-size:12px; }}
    .chart-metric-button:hover {{ background:#eef4ff; color:#1849a9; }}
    .chart-metric-button.active {{ background:#102033; color:#fff; box-shadow:0 3px 8px rgba(16,32,51,.16); }}
    .chart-stage {{ position:relative; min-height:270px; border:1px solid #e4e7ec; border-radius:12px; background:#fff; overflow:hidden; }}
    .chart-canvas {{ width:100%; min-height:270px; }}
    .daily-chart {{ width:100%; min-height:270px; display:block; overflow:visible; }}
    .chart-grid {{ stroke:#e4e7ec; stroke-width:1; stroke-dasharray:4 5; }}
    .chart-average-line {{ stroke:#f79009; stroke-width:2; stroke-dasharray:7 6; }}
    .chart-average-label {{ fill:#b54708; font-size:11px; font-weight:800; }}
    .chart-reference-line {{ stroke:#175cd3; stroke-width:2; stroke-dasharray:3 5; }}
    .chart-reference-label {{ fill:#1849a9; font-size:11px; font-weight:800; }}
    .chart-axis {{ fill:#667085; font-size:11px; }}
    .chart-bar {{ transition:opacity .15s ease; }}
    .chart-hit {{ fill:transparent; cursor:crosshair; }}
    .chart-hit:hover + .chart-hover-line {{ opacity:1; }}
    .chart-hover-line {{ opacity:0; stroke:#98a2b3; stroke-width:1; stroke-dasharray:3 3; pointer-events:none; }}
    .chart-tooltip {{ position:absolute; z-index:4; min-width:170px; max-width:220px; padding:10px 12px; border:1px solid #d0d5dd; border-radius:10px; background:rgba(255,255,255,.98); box-shadow:0 12px 26px rgba(16,24,40,.18); color:#101828; font-size:12px; line-height:1.45; pointer-events:none; opacity:0; transform:translateX(-50%); transition:opacity .12s ease; }}
    .chart-tooltip.visible {{ opacity:1; }}
    .chart-tooltip b {{ display:block; margin-bottom:4px; font-size:13px; }}
    .chart-tooltip-row {{ display:flex; justify-content:space-between; gap:14px; }}
    .chart-tooltip-row.active {{ color:#175cd3; font-weight:800; }}
    .chart-extreme-label {{ fill:#b42318; font-size:10px; font-weight:900; }}
    .chart-extreme-marker {{ fill:#d92d20; stroke:#fff; stroke-width:1.5; }}
    .campaign-config-grid {{ display:grid; grid-template-columns:repeat(4,minmax(145px,1fr)); gap:8px; margin:0 0 12px; }}
    .campaign-config-card {{ border:1px solid #dbe5f5; border-radius:10px; padding:9px 11px; background:#f8fbff; }}
    .campaign-config-card span {{ display:block; color:#667085; font-size:10px; font-weight:800; text-transform:uppercase; letter-spacing:.04em; }}
    .campaign-config-card b {{ display:block; margin-top:3px; color:#102033; font-size:14px; }}
    .campaign-config-inline {{ margin-top:3px; color:#1849a9; font-size:11px; font-weight:700; }}
    .listing-badges {{ display:flex; gap:4px; flex-wrap:wrap; margin-top:5px; }}
    .listing-mini-badge {{ display:inline-flex; align-items:center; padding:3px 6px; border-radius:999px; background:#f2f4f7; color:#475467; font-size:10px; line-height:1.2; font-weight:800; }}
    .listing-mini-badge.premium {{ background:#fff4e5; color:#b54708; }}
    .listing-mini-badge.classic {{ background:#eef4ff; color:#1849a9; }}
    .listing-mini-badge.shipping-on {{ background:#ecfdf3; color:#027a48; }}
    .listing-mini-badge.shipping-off {{ background:#fef3f2; color:#b42318; }}
    .child-table {{ margin-top:10px; border-spacing:0; }}
    .child-table th, .child-table td {{ font-size:12px; }}
    .ops-table .metrics-7d-cell {{ min-width:170px; white-space:normal; text-align:left; line-height:1.5; }}
    .metrics-7d-cell span {{ display:block; }}
    .metrics-7d-cell b {{ color:var(--ink); }}
    .metrics-7d-cell .up {{ color:var(--green); }}
    .metrics-7d-cell .down {{ color:var(--red); }}
    .metrics-7d {{ cursor:help; border-radius:5px; }}
    .metrics-7d:focus-visible {{ outline:2px solid #2563eb; outline-offset:3px; }}
    .metrics-float {{ position:fixed; z-index:10000; width:410px; max-width:calc(100vw - 24px); box-sizing:border-box; padding:14px; border:1px solid var(--line); border-radius:9px; background:#fff; color:var(--ink); box-shadow:0 5px 22px #10182830; font:12px/1.5 Arial,sans-serif; pointer-events:none; }}
    .metrics-float[hidden] {{ display:none; }}
    .metrics-float strong {{ display:block; margin-bottom:7px; }}
    .metrics-float-period, .metrics-float-note {{ color:var(--muted); font-size:11px; }}
    .metrics-float-period {{ margin-bottom:8px; }}
    .metrics-float-note {{ margin-top:9px; }}
    .metrics-float-grid {{ display:grid; grid-template-columns:minmax(68px,1fr) repeat(4,minmax(48px,auto)); gap:5px 9px; align-items:center; }}
    .metrics-float-grid .muted {{ color:var(--muted); font-size:10px; }}
    .metrics-float-grid .down {{ color:var(--red); }}
    .metrics-float-grid .up {{ color:var(--green); }}
      .period-picker {{ position:relative; z-index:30; margin:0 0 12px; overflow:visible; }}
      .period-picker summary {{ list-style:none; cursor:pointer; display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap; padding:14px 16px; }}
      .period-picker summary::-webkit-details-marker {{ display:none; }}
      .period-picker summary::after {{ content:'▾'; color:var(--muted); font-size:16px; }}
      .period-picker[open] summary::after {{ content:'▴'; }}
      .period-summary-meta {{ color:var(--muted); font-size:12px; font-weight:600; }}
      .period-popover {{ position:absolute; z-index:20; right:0; top:calc(100% + 8px); width:min(560px, calc(100vw - 32px)); padding:16px; background:var(--card); border:1px solid var(--line); border-radius:12px; box-shadow:0 12px 30px rgba(15,23,42,.16); }}
      .period-form {{ display:flex; gap:10px; align-items:flex-end; flex-wrap:wrap; }}
      .period-form label {{ display:flex; flex-direction:column; gap:5px; color:var(--muted); font-size:12px; font-weight:800; }}
      .period-form select, .period-form input {{ min-width:160px; width:auto; }}
      .period-form input {{ width:160px; }}
      .period-form button {{ align-self:flex-end; }}
      .period-form .field-group {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:10px; width:100%; }}
      .period-form .field-group[hidden] {{ display:none; }}
      .period-warning {{ margin-top:10px; color:var(--orange); font-weight:800; }}
      @media (max-width:700px) {{ .period-popover {{ position:static; width:auto; }} .period-form {{ align-items:stretch; }} .period-form label, .period-form select, .period-form input, .period-form button {{ width:100%; min-width:0; }} .period-form .field-group {{ grid-template-columns:1fr; }} }}
    @media (max-width:1100px) {{ main {{ width:calc(100vw - 16px); }} .kpis {{ grid-template-columns:repeat(2,1fr); }} .grid {{ grid-template-columns:1fr; }} .abc-summary {{ grid-template-columns:1fr; }} .topbar {{ align-items:flex-start; flex-direction:column; }} .scroll-frame {{ height:58vh; max-height:58vh; min-height:300px; }} .detail-grid {{ grid-template-columns:1fr; }} .listing-facts {{ grid-template-columns:repeat(2,minmax(0,1fr)); }} .table-help {{ flex-direction:column; }} .table-help-side {{ justify-content:flex-start; text-align:left; }} .chart-head {{ align-items:stretch; }} .chart-metric-tabs {{ width:100%; }} .chart-metric-button {{ flex:1 1 auto; }} .campaign-config-grid {{ grid-template-columns:repeat(2,minmax(0,1fr)); }} .campaign-child-tools {{ align-items:stretch; flex-direction:column; }} .campaign-child-tools input {{ width:100%; }} .campaign-child-count {{ white-space:normal; }} .whatsapp-support span {{ display:none; }} .whatsapp-support {{ right:14px; bottom:14px; padding:12px; }} }}
    @media (max-width:700px) {{
      .detail-modal-backdrop {{ padding:0; }}
      .detail-modal-shell {{ width:100vw; max-width:100vw; height:100dvh; max-height:none; border:0; border-radius:0; }}
      .detail-modal-head {{ padding:12px; }}
      .detail-modal-tabs {{ grid-auto-flow:row; grid-template-columns:repeat(2,minmax(0,1fr)); grid-auto-columns:auto; min-width:0; min-height:98px; padding:8px 12px; overflow:hidden; }}
      .detail-modal-tabs button {{ width:100%; min-width:0; }}
      .detail-modal-body {{ padding:12px; }}
      .detail-modal-body .detail-grid {{ grid-template-columns:1fr; }}
      .detail-modal-body .detail-block {{ min-width:0; }}
      .detail-modal-body .child-table {{ display:block; width:100%; min-width:0; border:0; background:transparent; }}
      .detail-modal-body .child-table thead {{ display:none; }}
      .detail-modal-body .child-table tbody {{ display:grid; gap:10px; }}
      .detail-modal-body .child-table tr {{ display:grid; grid-template-columns:repeat(2,minmax(0,1fr)); gap:8px; padding:12px; border:1px solid var(--line); border-radius:10px; background:#fff; }}
      .detail-modal-body .child-table td {{ display:block; min-width:0; padding:0; border:0; overflow-wrap:anywhere; white-space:normal; text-align:left; }}
      .detail-modal-body .child-table td::before {{ content:attr(data-label); display:block; margin-bottom:2px; color:var(--muted); font-size:10px; font-weight:800; text-transform:uppercase; }}
      .detail-modal-body .child-table td:nth-child(-n+4), .detail-modal-body .child-table td:last-child {{ grid-column:1/-1; }}
    }}
    @media (max-width:900px) {{ .finance-grid {{ grid-template-columns:repeat(2,minmax(150px,1fr)); }} }}
    @media (max-width:700px) {{ .promotion-panel-grid {{ grid-template-columns:1fr; }} .promotion-discount-breakdown {{ grid-template-columns:1fr; }} .promotion-form label, .promotion-form input, .promotion-form button {{ width:100%; }} .page-nav {{ overflow-x:auto; padding-bottom:4px; }} .page-tab {{ flex:0 0 auto; }} .finance-grid {{ grid-template-columns:1fr; }} }}
  </style>
</head>
<body>
  <header>
    <div class="topbar">
      <div class="brand">
        {f'<img class="brand-logo" src="{logo_uri}" alt="Un Clic Marketplace">' if logo_uri else ''}
        <div>
          <h1>Dashboard ADS Mercado Livre{title_suffix}</h1>
          <div class="sub">Modelo analitico para tomada de decisao: TACOS como criterio principal, ROAS apenas informativo.</div>
          <div class="version-tag">Layout tabelas internas v6</div>
        </div>
      </div>
      <div class="top-actions">
        <a class="secondary-action" href="/">Nova analise</a>
        <button class="secondary-action" id="downloadHtml" type="button">Baixar HTML com dados</button>
        <button class="primary-action" id="exportSales" type="button">Gerar excel de vendas</button>
      </div>
    </div>
  </header>
  <main>
    {demo_notice}
    <nav class="page-nav" aria-label="Visoes do dashboard">
      <button class="page-tab active" data-view="operational" type="button">Operacional</button>
      <button class="page-tab" data-view="abc" type="button">Curva ABC</button>
      <button class="page-tab" data-view="promotions" type="button">Promoções</button>
      <button class="page-tab" data-view="finance" type="button">Custos e impostos</button>
    </nav>
    {f'<section class="online-notice">{online_notice}</section>' if online_notice else ''}
    {f'<section class="online-notice" role="status">{offline_notice}</section>' if offline_notice else ''}
    {online_period_filter}
    <section class="kpis" id="kpis"></section>
    {account_daily_chart}
    <section class="view active" id="view-operational">
      <section class="grid">
        <div class="card">
          <h2>Alertas principais</h2>
          <div id="alerts"></div>
          <p class="note">A visao de investimento sem vendas usa a receita atribuida pelo ADS. Ela ajuda a evitar TACOS/ROAS falsamente bons.</p>
        </div>
        <div class="card">
          <h2>Leitura auxiliar de CTR e CVR</h2>
          <table>
            <tr><th>Cenario</th><th>Leitura recomendada</th></tr>
            <tr><td>CTR baixo + muitas impressoes</td><td>Revisar imagem, titulo, preco, frete e relevancia.</td></tr>
            <tr><td>CTR alto + sem venda</td><td>Problema provavelmente depois do clique: preco, prazo, reputacao, pagina, variacao ou oferta.</td></tr>
            <tr><td>CTR bom + TACOS saudavel</td><td>Candidato a escala, validando margem e estoque.</td></tr>
            <tr><td>CTR baixo mas vende com TACOS bom</td><td>Nao pausar automaticamente; pode ser produto de nicho ou ticket maior.</td></tr>
            <tr><td>CTR baixo + CVR baixo</td><td>Problema antes e depois do clique; revisar anuncio e oferta.</td></tr>
            <tr><td>CTR alto + CVR baixo</td><td>Anuncio atrai, mas a pagina/oferta nao convence.</td></tr>
            <tr><td>CTR baixo + CVR alto</td><td>Poucos clicam, mas quem clica compra; melhorar atratividade para ganhar volume.</td></tr>
            <tr><td>CVR alto + TACOS ruim</td><td>Vende, mas o clique esta caro ou a margem nao cobre.</td></tr>
            <tr><td>CVR baixo + TACOS bom</td><td>Nao pausar automaticamente; pode ter baixo volume ou ticket alto.</td></tr>
          </table>
        </div>
      </section>
      <div class="toolbar">
        <div class="toolbar-left">
          <div class="control-block">
            <label for="contextSelect">Contexto / filtro de analise</label>
            <select id="contextSelect">
              <option value="all" selected>Todos os itens</option>
              <option value="active">Publicidade ativa</option>
              <option value="ended">Publicidade encerrada (confirmada)</option>
              <option value="unknownAds">Publicidade sem status confirmado</option>
              <option value="noReturn">Gasto sem retorno ADS</option>
              {offline_context_option}
              <option value="highTacos">TACOS fora da meta</option>
              <option value="adsDependency">Dependencia de Ads &gt; 50%</option>
              <option value="priceAboveAvg">Preco acima da media &gt; 5%</option>
              <option value="attention">Requer atencao</option>
              <option value="opportunity">Oportunidade para anunciar</option>
            </select>
          </div>
          <div class="control-block">
            <label>Visualizar por</label>
            <div class="segmented" id="viewMode">
              <button class="active" data-view-mode="hybrid" type="button">Híbrida</button>
              <button data-view-mode="family" type="button">Família</button>
              <button data-view-mode="variation" type="button">Variação/MLBU</button>
              <button data-view-mode="mlb" type="button">MLB</button>
              <button data-view-mode="sku" type="button">SKU</button>
              <button data-view-mode="campaign" type="button">Campanha</button>
            </div>
          </div>
        </div>
        <input id="search" placeholder="Buscar família, MLBU, SKU, MLB, título ou campanha">
      </div>
      <section class="card table-card">
        <div class="table-card-head">
          <h2 id="tableTitle">Todos com decisao</h2>
          <div class="table-display-controls" aria-label="Tamanho da tabela">
            <span class="muted">Tamanho da tabela</span>
            <button id="tableZoomOut" type="button" title="Diminuir tabela">-</button>
            <span class="table-zoom-value" id="tableZoomValue">100%</span>
            <button id="tableZoomIn" type="button" title="Aumentar tabela">+</button>
            <button id="tableZoomFit" type="button">Ajustar a largura</button>
            <button id="tableZoomReset" type="button">Restaurar</button>
          </div>
        </div>
        <div class="scroll-frame" id="table"></div>
        <div class="table-help">
          <div>
            <strong>Como interpretar esta tabela</strong>
            <p id="tableHelpText">O produto pai consolida valores absolutos e recalcula as taxas. Cada filho preserva os dados do anuncio e da condicao de venda.</p>
          </div>
          <div class="table-help-side">
            <span class="muted" id="tableHelpMeta"></span>
            <button class="secondary-action" id="tableTop" type="button">Voltar ao topo</button>
          </div>
        </div>
      </section>
    </section>
    <section class="view" id="view-abc">
      <section class="card abc-panel">
        <div class="abc-head">
          <div>
            <h2>Curva ABC de vendas</h2>
            <p class="note">Classifica o que mais pesa no resultado. A fica ate 80% acumulado, B ate 95%, C o restante.</p>
          </div>
          <div class="abc-controls">
            <span class="muted">Ver por</span>
            <button data-abc-mode="hybrid" class="active" type="button">Híbrida</button>
            <button data-abc-mode="family" type="button">Familia</button>
            <button data-abc-mode="variation" type="button">Variacao/MLBU</button>
            <button data-abc-mode="sku" type="button">SKU</button>
            <button data-abc-mode="product" type="button">Anuncio</button>
            <span class="muted">Ordenar por</span>
            <button data-abc-metric="units" type="button">Unidades vendidas</button>
            <button data-abc-metric="totalRevenue" class="active" type="button">Faturamento</button>
            <button data-abc-metric="investment" type="button">Investimento</button>
            <span class="muted">Ordem</span>
            <button data-abc-direction="desc" class="active" type="button">Maior para menor</button>
            <button data-abc-direction="asc" type="button">Menor para maior</button>
          </div>
        </div>
        <div class="abc-summary" id="abcSummary"></div>
        <div class="toolbar">
          <input id="abcSearch" placeholder="Buscar familia, MLBU, SKU, MLB, titulo ou campanha">
        </div>
        <div class="scroll-frame" id="abcTable"></div>
      </section>
    </section>
    <section class="view" id="view-online-beta">
      <section class="card">
        <div style="display:flex;justify-content:space-between;gap:16px;align-items:flex-start;flex-wrap:wrap">
          <div>
            <h2>Online Beta</h2>
            <p class="note">Leitura somente consulta para comparar o XLSX com o dado autenticado do cliente no agente-ml. Nao altera cache, campanha nem planilha.</p>
          </div>
          <div class="muted" id="onlineBetaPeriod"></div>
        </div>
        <div class="beta-grid" id="onlineBetaSummary"></div>
        <div id="onlineBetaStatus" class="note"></div>
        <div class="scroll-frame" id="onlineBetaTable" style="margin-top:12px"></div>
      </section>
    </section>
    <section class="view" id="view-promotions">
      <section class="card">
        <h2>Central de promoções</h2>
        <p class="note">As campanhas da conta aparecem automaticamente. Abra uma campanha para ver os anúncios participantes ou elegíveis; a busca abaixo continua disponível para filtrar por SKU, MLB, MLBU ou família.</p>
        <div class="promotion-option">
          <h3>Campanhas da conta</h3>
          <div class="muted">Selecione uma campanha para listar seus anúncios. Nenhuma alteração é aplicada ao abrir ou consultar.</div>
          <div id="promotionAccountCampaigns" aria-live="polite"><span class="muted">Abra a guia Promoções para carregar as campanhas.</span></div>
        </div>
        <form id="promotionGuideForm" class="promotion-form">
          <label>SKU, MLB, MLBU ou família<input id="promotionGuideMlb" type="text" placeholder="LAZ-2X2, MLB6188463888 ou família" autocomplete="off" required></label>
          <label>Margem mínima (%)<input id="promotionMarginTarget" type="number" min="0" max="100" step="0.1" value="15"></label>
          <button type="submit">Consultar promoções</button>
        </form>
        <div class="promotion-option">
          <h3>Varredura consultiva da conta</h3>
          <div class="muted">Consulta somente anúncios cujos SKUs possuem custo e perfil fiscal salvos. Cada SKU respeita seu próprio piso de margem. Nenhuma promoção é aplicada nesta etapa.</div>
          <div class="promotion-bulk-toolbar"><button type="button" id="promotionAccountScan">Analisar SKUs com custo salvo</button><button type="button" id="promotionAccountScanCancel" class="secondary-action" hidden>Interromper consulta</button><span id="promotionAccountScanStatus" class="muted"></span></div>
        </div>
        <div id="promotionGuideResult" aria-live="polite"></div>
        <div id="promotionBulkJobs" class="promotion-bulk-summary" aria-live="polite"><span class="muted">Nenhum lote massivo consultado nesta sessão.</span></div>
        <details class="promotion-audit"><summary>Histórico de confirmações</summary><button type="button" id="promotionAuditLoad">Atualizar histórico</button><div id="promotionAuditResult" class="note" aria-live="polite">Abra para consultar as confirmações desta conta.</div></details>
      </section>
    </section>
    <aside id="promotionJobMonitor" class="promotion-job-monitor" aria-live="polite"></aside>
    <section class="view" id="view-finance">
      <section class="card finance-layout">
        <div>
          <h2>Custos e impostos por SKU</h2>
          <p class="note" role="status">Ambiente beta: os custos cadastrados aqui ficam somente no beta. Para usar custos novos no painel principal, cadastre-os no principal.</p>
          <p class="note">Cadastre cada produto individualmente. Custo, origem e parâmetros fiscais por SKU ficam na base compartilhada com a Inteligência de Vendas e alimentam a margem líquida estimada das promoções.</p>
        </div>
        <div>
          <div class="finance-sku-toolbar">
            <label class="finance-field">Buscar família, SKU, anúncio ou título<input class="finance-search" id="financeSkuSearch" placeholder="Ex.: família, SCH-447 ou MLB..."></label>
            <button class="primary-action" id="financeBulkEdit" type="button" disabled>Editar selecionados</button>
          </div>
          <div class="finance-table-wrap"><table class="finance-table"><thead><tr><th><input id="financeSelectAll" type="checkbox" aria-label="Selecionar todos os produtos exibidos"></th><th>SKU</th><th>Anúncio</th><th>Família</th><th>Título</th><th class="num">Preço atual</th><th class="num">Custo</th><th>Fiscal do produto</th><th>Ação</th></tr></thead><tbody id="financeSkuRows"></tbody></table></div>
          <div class="finance-status" id="financeStatus" aria-live="polite"></div>
        </div>
      </section>
    </section>
  </main>
  <div class="finance-modal-backdrop" id="financeSkuModal" aria-hidden="true">
    <section class="finance-modal-shell" role="dialog" aria-modal="true" aria-labelledby="financeSkuModalTitle">
      <header class="finance-modal-head"><div><h2 id="financeSkuModalTitle">Editar produto</h2><div class="muted" id="financeSkuModalSubtitle"></div></div><button type="button" id="financeSkuModalClose" aria-label="Fechar">×</button></header>
      <div class="finance-modal-body"><div class="finance-grid">
        <label class="finance-field">Regime tributário<select id="skuFiscalTaxRegime"><option value="simple">Simples Nacional</option><option value="presumed">Lucro Presumido</option><option value="real">Lucro Real</option></select></label>
        <label class="finance-field">Custo unitário (R$)<input id="skuFiscalCost" type="number" min="0" step="0.01"></label>
        <label class="finance-field">Margem mínima em promoções (%)<input id="skuPromotionMinimumMargin" type="number" min="0" max="100" step="0.1"></label>
        <label class="finance-field sku-simple">Imposto do Simples (%)<input id="skuFiscalSimpleTax" type="number" min="0" step="0.01"></label>
        <label class="finance-field">Custo Flex por pedido (R$)<input id="skuFiscalFlexCost" type="number" min="0" step="0.01"></label>
        <label class="finance-field sku-detailed">Origem do produto<select id="skuFiscalOrigin"><option value="unknown">Não informado</option><option value="national">Nacional</option><option value="imported_direct">Importado diretamente</option><option value="imported_domestic">Importado adquirido no Brasil</option></select></label>
        <label class="finance-field sku-detailed">UF de origem<select id="skuFiscalOriginState"><option value="">Não informado</option><option>AC</option><option>AL</option><option>AP</option><option>AM</option><option>BA</option><option>CE</option><option>DF</option><option>ES</option><option>GO</option><option>MA</option><option>MT</option><option>MS</option><option>MG</option><option>PA</option><option>PB</option><option>PR</option><option>PE</option><option>PI</option><option>RJ</option><option>RN</option><option>RS</option><option>RO</option><option>RR</option><option>SC</option><option>SP</option><option>SE</option><option>TO</option></select></label>
        <label class="finance-field sku-detailed">Custo informado<select id="skuFiscalCostBasis"><option value="gross">Bruto, antes dos créditos</option><option value="net">Líquido, créditos já descontados</option></select></label>
        <label class="finance-field">Origem dos parâmetros<select id="skuFiscalEvidence"><option value="pending">Pendente de validação</option><option value="user_informed">Informado pelo usuário</option><option value="document_confirmed">Confirmado por documento</option></select></label>
        <label class="finance-field sku-detailed">Preenchimento fiscal<select id="skuFiscalCalculationMode"><option value="automatic">Automático por origem e destino</option><option value="manual">Manual para regra diferenciada</option></select></label>
        <label class="finance-field sku-detailed">UF de destino<select id="skuFiscalDestinationState"><option value="">Não informado</option><option>AC</option><option>AL</option><option>AP</option><option>AM</option><option>BA</option><option>CE</option><option>DF</option><option>ES</option><option>GO</option><option>MA</option><option>MT</option><option>MS</option><option>MG</option><option>PA</option><option>PB</option><option>PR</option><option>PE</option><option>PI</option><option>RJ</option><option>RN</option><option>RS</option><option>RO</option><option>RR</option><option>SC</option><option>SP</option><option>SE</option><option>TO</option></select></label>
        <label class="finance-field sku-detailed">Tipo de venda<select id="skuFiscalSaleType"><option value="b2c">B2C - consumidor final</option><option value="b2b">B2B - empresa contribuinte</option></select></label>
        <label class="finance-field sku-real">IPI entrada (%)<input id="skuFiscalIpiInput" type="number" min="0" step="0.01"></label>
        <label class="finance-field sku-real">ICMS entrada (%)<input id="skuFiscalIcmsInput" type="number" min="0" step="0.01"></label>
        <label class="finance-field sku-real">PIS/COFINS entrada (%)<input id="skuFiscalPisInput" type="number" min="0" step="0.01"></label>
        <label class="finance-field sku-real">IPI saída (%)<input id="skuFiscalIpiOutput" type="number" min="0" step="0.01"></label>
        <label class="finance-field sku-real">ICMS saída (%)<input id="skuFiscalIcmsOutput" type="number" min="0" step="0.01"></label>
        <label class="finance-field sku-real">PIS/COFINS saída (%)<input id="skuFiscalPisOutput" type="number" min="0" step="0.01"></label>
        <label class="finance-field sku-presumed">Tributos efetivos Presumido (%)<input id="skuFiscalPresumedRate" type="number" min="0" step="0.01"></label>
        <label class="finance-field sku-detailed">DIFAL<select id="skuFiscalDifal"><option value="pending">Pendente de validação</option><option value="enabled">Aplicar</option><option value="disabled">Não aplicar - cenário validado</option></select></label>
        <label class="finance-field sku-detailed">ICMS interno destino (%)<input id="skuFiscalDestinationIcms" type="number" min="0" step="0.01"></label>
        <label class="finance-field sku-real">Crédito fiscal sobre frete<select id="skuFiscalFreightCredit"><option value="disabled">Não aproveitar</option><option value="enabled">Aproveitar no Lucro Real</option></select></label>
        <label class="finance-field sku-real">ICMS crédito do frete (%)<input id="skuFiscalFreightIcms" type="number" min="0" step="0.01"></label>
        <label class="finance-field sku-detailed">ICMS-ST / antecipação<select id="skuFiscalStDecision"><option value="unknown">Desconhecido</option><option value="included_in_cost">Incluído no custo</option><option value="out_of_scope">Fora do escopo</option></select></label>
      </div><p class="note">Campos sem comprovação permanecem não informados ou pendentes; zero não será tratado como alíquota comprovada nesta etapa.</p></div>
      <footer class="finance-modal-actions"><button type="button" class="secondary-action" id="financeSkuModalCancel">Cancelar</button><button type="button" class="primary-action" id="financeSkuModalSave">Salvar produto</button></footer>
    </section>
  </div>
  <div class="detail-modal-backdrop" id="detailModal" aria-hidden="true">
    <section class="detail-modal-shell" role="dialog" aria-modal="true" aria-labelledby="detailModalHeading">
      <header class="detail-modal-head">
        <div class="detail-modal-identity" id="detailModalIdentity"></div>
        <button class="detail-modal-close" id="detailModalClose" type="button" aria-label="Fechar leitura">×</button>
      </header>
      <nav class="detail-modal-tabs" id="detailModalTabs" aria-label="Seções da leitura"></nav>
      <div class="detail-modal-body" id="detailModalBody"></div>
    </section>
  </div>
  <a class="whatsapp-support" href="https://wa.me/5511998397385?text=Oi%2C%20estou%20precisando%20de%20suporte%20no%20Dash%20Ads." target="_blank" rel="noopener noreferrer" aria-label="Pedir suporte pelo WhatsApp">
    <svg viewBox="0 0 32 32" aria-hidden="true"><path d="M19.11 17.21c-.26-.13-1.54-.76-1.78-.85-.24-.09-.41-.13-.59.13-.17.26-.67.85-.82 1.02-.15.17-.3.2-.56.07-.26-.13-1.09-.4-2.08-1.28-.77-.68-1.29-1.53-1.44-1.79-.15-.26-.02-.4.11-.53.12-.12.26-.3.39-.46.13-.15.17-.26.26-.43.09-.17.04-.33-.02-.46-.07-.13-.59-1.41-.8-1.93-.21-.51-.43-.44-.59-.45h-.5c-.17 0-.46.07-.7.33-.24.26-.91.89-.91 2.17s.93 2.52 1.06 2.69c.13.17 1.83 2.8 4.44 3.93.62.27 1.1.43 1.48.55.62.2 1.19.17 1.64.1.5-.07 1.54-.63 1.76-1.24.22-.61.22-1.13.15-1.24-.06-.12-.23-.18-.49-.31zM16.04 3.2A12.73 12.73 0 0 0 5.2 22.6L3.4 29.2l6.76-1.77a12.72 12.72 0 1 0 5.88-24.23zm0 22.88c-2.03 0-4.02-.55-5.75-1.59l-.41-.24-4.01 1.05 1.07-3.91-.27-.4a10.16 10.16 0 1 1 9.37 5.09z"/></svg>
    <span>Suporte pelo WhatsApp</span>
  </a>
  {stock_script()}
  <script>
    const DATA = {payload};
    const IS_OFFLINE = {"true" if not online_mode else "false"};
    {GROUP_CHILDREN_EXPAND_JS}
    expandGroupChildren(DATA);
    const PROMOTION_BULK_ENABLED = DATA.promotionApi?.bulkEnabled === true;
    const allItems = Array.isArray(DATA.items) ? DATA.items : [];
    for (const groups of [DATA.skuAds, DATA.campaignAds]) {{
      for (const group of groups || []) for (const child of group.children || []) {{
        if (Number.isInteger(child.dailySeriesItemIndex)) {{
          child.dailySeries = allItems[child.dailySeriesItemIndex]?.dailySeries || [];
          delete child.dailySeriesItemIndex;
        }}
      }}
    }}
    DATA.decisionItems ??= allItems.filter(item => item && item.sku);
    DATA.adsNoSales ??= allItems.filter(item => Number(item?.investment || 0) > 0 && Number(item?.adsRevenue || 0) <= 0);
    DATA.highTacos ??= allItems.filter(item => Number(item?.investment || 0) > 0 && Number(item?.tacos || 0) > 0.03);
    DATA.salesNoAds ??= allItems.filter(item => Number(item?.units || 0) > 0 && Number(item?.investment || 0) === 0);
    DATA.adsByProduct ??= DATA.decisionItems;
    DATA.finishedNoSku ??= allItems.filter(item => !item?.sku);
    const brl = value => value.toLocaleString('pt-BR', {{ style:'currency', currency:'BRL' }});
    const pct = value => (value * 100).toLocaleString('pt-BR', {{ minimumFractionDigits:2, maximumFractionDigits:2 }}) + '%';
    const ctrText = item => item?.adsCtrAvailable === false ? 'N/D' : pct(item?.ctr || 0);
    const cvrText = item => item?.adsCvrAvailable === false ? 'N/D' : pct(item?.cvr || 0);
    const revenueText = item => IS_OFFLINE && item?.salesCoverageComplete === false ? 'N/D' : brl(item?.totalRevenue || 0);
    const tacosText = item => Number(item?.tacosBaseRevenue || 0) > 0 ? pct(Number(item?.tacos || 0)) : 'N/D';
    const skuScopeNote = item => item?.skuIsReference ? 'SKU de referência; vendas e unidades do MLB inteiro' : '';
    const num = value => value.toLocaleString('pt-BR', {{ maximumFractionDigits:0 }});
    const safe = value => String(value || '').replace(/[&<>"]/g, ch => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[ch]));
    function saoPauloDateParts(value) {{
      const date = value instanceof Date ? value : new Date(value);
      if (Number.isNaN(date.getTime())) return null;
      const parts = new Intl.DateTimeFormat('pt-BR', {{
        timeZone:'America/Sao_Paulo', year:'numeric', month:'2-digit', day:'2-digit'
      }}).formatToParts(date);
      return Object.fromEntries(parts.filter(part => part.type !== 'literal').map(part => [part.type, part.value]));
    }}
    function formatLastSaleDate(value, nowValue = new Date()) {{
      if (!value) return '';
      const date = new Date(value);
      const sale = saoPauloDateParts(date);
      const today = saoPauloDateParts(nowValue);
      if (!sale || !today) return String(value);
      const saleDay = Date.UTC(Number(sale.year), Number(sale.month) - 1, Number(sale.day));
      const todayDay = Date.UTC(Number(today.year), Number(today.month) - 1, Number(today.day));
      const elapsedDays = Math.round((todayDay - saleDay) / 86400000);
      if (elapsedDays === 0) return 'hoje';
      if (elapsedDays === 1) return 'ontem';
      const weekday = new Intl.DateTimeFormat('pt-BR', {{ timeZone:'America/Sao_Paulo', weekday:'long' }}).format(date);
      const month = new Intl.DateTimeFormat('pt-BR', {{ timeZone:'America/Sao_Paulo', month:'long' }}).format(date);
      return `${{weekday.charAt(0).toUpperCase() + weekday.slice(1)}}, ${{sale.day}} de ${{month}} de ${{sale.year}}`;
    }}
    let currentContext = 'all';
    let currentViewMode = 'hybrid';
    let tableZoom = (() => {{
      try {{ return Number(localStorage.getItem('dashboardAdsTableZoom')) || 1; }} catch (error) {{ return 1; }}
    }})();
    const detailItems = new Map();
    let activeDetailKey = '';
    let activeDetailTab = 'performance';
    let campaignChildQuery = '';
    let campaignChildSort = {{ key:'orders', direction:'desc' }};
    const familyExpanded = new Set();
    const mlbuExpanded = new Set();
    const skuExpanded = new Set();
    const dailyChartMetric = new Map();
    const promotionState = new Map();
    const promotionDateDrafts = new Map();
    let promotionGuideItem = null;
    let promotionMarginTarget = 15;
    let promotionCampaignCatalog = {{loading:false, loaded:false, campaigns:[], error:''}};
    let promotionJobPollTimer = null;
    let promotionAccountScanCancelled = false;
    let activePromotionConfigKey = '';
    let financeProfile = {{
      costBySku: {{}}, costByKey: {{}}, profitTaxRate: 0, flexCarrierCost: 0,
      fiscalMode: 'simple', taxRegime: 'real', fiscalProfile: {{}}, fiscalBySku: {{}}
    }};
    let financeLoaded = false;
    let activeFinanceSku = '';
    let activeFinanceSkus = [];
    let activeFinanceExpected = {{}};
    let activeFinanceBulk = false;
    let activeFinanceDirty = new Set();
    const selectedFinanceSkus = new Set();
    let sortState = {{ key:'revenue', direction:1 }};
    let abcMode = 'hybrid';
    let abcMetric = 'totalRevenue';
    let abcDirection = 'desc';
    const titles = {{
      items:'Todos os anuncios',
      decisionItems:'Todos com decisao',
      adsNoSales:'Investimento sem venda ADS',
      highTacos:'TACOS acima da meta',
      salesNoAds:'Venda sem ADS',
      skuAds:'Publicidade por SKU',
      adsByProduct:'Anuncios por produto',
      finishedNoSku:'Anuncios finalizados sem SKU'
    }};
    const viewLabels = {{ hybrid:'Híbrida', family:'Família', variation:'Variação/MLBU', mlb:'MLB', sku:'SKU', campaign:'Campanha' }};
    const contextLabels = {{
      all:'Todos os itens', active:'Publicidade ativa', ended:'Publicidade encerrada (confirmada)', unknownAds:'Publicidade sem status confirmado',
      noReturn:'Gasto sem retorno ADS', highTacos:'TACOS fora da meta',
      lowCtrAds:'CTR Ads abaixo de 3% (1.000+ impressões)',
      adsDependency:'Dependencia de Ads > 50%', priceAboveAvg:'Preco acima da media > 5%', attention:'Requer atencao',
      opportunity:'Oportunidade para anunciar'
    }};
    const financeField = id => document.getElementById(id);
    const financeIcmsInternalRates = {{AC:19,AL:20.5,AM:20,AP:18,BA:20.5,CE:20,DF:20,ES:17,GO:19,MA:23,MG:18,MS:17,MT:17,PA:19,PB:20,PE:20.5,PI:22.5,PR:19.5,RJ:20,RN:20,RO:19.5,RR:20,RS:17,SC:17,SE:19,SP:18,TO:20}};
    const financeDifalDoubleBaseStates = new Set(['AL','BA','ES','GO','MG','PA','PE','PI','PR','RO','RS','SE','TO']);
    const financeInterstateSevenFrom = new Set(['MG','PR','RJ','RS','SC','SP']);
    const financeInterstateSevenTo = new Set(['AC','AL','AM','AP','BA','CE','DF','ES','GO','MA','MS','MT','PA','PB','PE','PI','RN','RO','RR','SE','TO']);
    const financeNumber = id => {{
      const value = Number(String(financeField(id)?.value || '').replace(',', '.'));
      return Number.isFinite(value) && value >= 0 ? value : 0;
    }};
    function financeSkuItems() {{
      const rows = new Map();
      allItems.forEach(item => {{
        const sku = String(item?.sku || '').trim();
        if (!sku) return;
        const key = sku.toLocaleUpperCase('pt-BR');
        const prior = rows.get(key);
        if (!prior || Number(item.totalRevenue || item.revenue || 0) > Number(prior.totalRevenue || prior.revenue || 0)) rows.set(key, item);
      }});
      return [...rows.values()].sort((a, b) => String(a.sku).localeCompare(String(b.sku), 'pt-BR'));
    }}
    function financeSetStatus(message, kind = '') {{
      const node = financeField('financeStatus');
      if (!node) return;
      node.textContent = message;
      node.className = `finance-status ${{kind}}`;
    }}
    function fillFinanceForm() {{
      renderFinanceRows();
    }}
    function visibleFinanceItems() {{
      const query = String(financeField('financeSkuSearch')?.value || '').trim().toLocaleLowerCase('pt-BR');
      return financeSkuItems().filter(item => !query || [item.sku, item.code, item.title, item.familyId, item.familyName]
        .some(value => String(value || '').toLocaleLowerCase('pt-BR').includes(query)));
    }}
    function syncFinanceBulkControls(rows = visibleFinanceItems()) {{
      const visibleSkus = rows.map(item => String(item.sku || '').trim()).filter(Boolean);
      const selectedVisible = visibleSkus.filter(sku => selectedFinanceSkus.has(sku));
      const selectAll = financeField('financeSelectAll');
      if (selectAll) {{
        selectAll.checked = visibleSkus.length > 0 && selectedVisible.length === visibleSkus.length;
        selectAll.indeterminate = selectedVisible.length > 0 && selectedVisible.length < visibleSkus.length;
      }}
      const bulk = financeField('financeBulkEdit');
      if (bulk) {{
        bulk.disabled = selectedFinanceSkus.size === 0;
        bulk.textContent = selectedFinanceSkus.size ? `Editar selecionados (${{selectedFinanceSkus.size}})` : 'Editar selecionados';
      }}
    }}
    function renderFinanceRows() {{
      const target = financeField('financeSkuRows');
      if (!target) return;
      const rows = visibleFinanceItems();
      target.innerHTML = rows.map(item => {{
        const sku = String(item.sku || '').trim();
        const value = Object.prototype.hasOwnProperty.call(financeProfile.costBySku || {{}}, sku) ? financeProfile.costBySku[sku] : '';
        const profile = (financeProfile.fiscalBySku || {{}})[sku] || {{}};
        const saved = value !== '' || Object.keys(profile).length > 0;
        const evidencePending = saved && !['user_informed','document_confirmed'].includes(String(profile.evidenceStatus || ''));
        const status = saved ? (evidencePending ? 'Salvo · validação pendente' : 'Salvo') : 'Não cadastrado';
        return `<tr><td><input type="checkbox" data-finance-select="${{safe(sku)}}" aria-label="Selecionar ${{safe(sku)}}" ${{selectedFinanceSkus.has(sku) ? 'checked' : ''}}></td><td><b>${{safe(sku)}}</b></td><td>${{safe(item.code || '—')}}</td><td>${{safe(item.familyName || item.familyId || '—')}}</td><td>${{safe(item.title || '—')}}</td><td class="num">${{brl(Number(item.currentPrice || item.lastPrice || 0))}}</td><td class="num">${{value === '' ? 'Não informado' : brl(Number(value))}}</td><td><span class="finance-profile-badge ${{saved ? 'complete' : ''}}">${{status}}</span></td><td><button type="button" class="secondary-action" data-finance-edit="${{safe(sku)}}">Editar</button></td></tr>`;
      }}).join('') || '<tr><td colspan="9">Nenhum SKU encontrado nesta análise.</td></tr>';
      syncFinanceBulkControls(rows);
    }}
    const skuFiscalOptionalNumber = id => {{
      const raw = String(financeField(id)?.value || '').trim().replace(',', '.');
      if (!raw) return null;
      const value = Number(raw);
      return Number.isFinite(value) && value >= 0 ? value : null;
    }};
    function syncSkuFiscalVisibility() {{
      const regime = financeField('skuFiscalTaxRegime')?.value || 'simple';
      if (activeFinanceBulk && regime === '__unchanged__') {{
        document.querySelectorAll('.sku-simple,.sku-detailed,.sku-real,.sku-presumed').forEach(node => node.hidden = false);
        return;
      }}
      const real = regime === 'real';
      const presumed = regime === 'presumed';
      document.querySelectorAll('.sku-simple').forEach(node => node.hidden = regime !== 'simple');
      document.querySelectorAll('.sku-detailed').forEach(node => node.hidden = regime === 'simple');
      document.querySelectorAll('.sku-real').forEach(node => node.hidden = !real);
      document.querySelectorAll('.sku-presumed').forEach(node => node.hidden = !presumed);
    }}
    function setSkuFiscalNumber(id, value) {{ financeField(id).value = value == null ? '' : value; }}
    function financeInterstateRate(origin, destination, productOrigin) {{
      if (!origin || !destination) return null;
      if (origin === destination) return financeIcmsInternalRates[origin] ?? null;
      if (String(productOrigin || '').startsWith('imported')) return 4;
      return financeInterstateSevenFrom.has(origin) && financeInterstateSevenTo.has(destination) ? 7 : 12;
    }}
    function syncSkuFiscalAutomaticFields() {{
      if (activeFinanceBulk) {{
        ['skuFiscalIcmsOutput','skuFiscalDestinationIcms','skuFiscalPisOutput'].forEach(id => {{ const node = financeField(id); if (node) node.readOnly = false; }});
        return;
      }}
      const automatic = financeField('skuFiscalCalculationMode')?.value === 'automatic';
      const origin = financeField('skuFiscalOriginState')?.value || '';
      const destination = financeField('skuFiscalDestinationState')?.value || '';
      const productOrigin = financeField('skuFiscalOrigin')?.value || 'unknown';
      const output = financeInterstateRate(origin, destination, productOrigin);
      const destinationRate = financeIcmsInternalRates[destination];
      if (automatic) {{
        setSkuFiscalNumber('skuFiscalIcmsOutput', output);
        setSkuFiscalNumber('skuFiscalDestinationIcms', destinationRate);
        const regime = financeField('skuFiscalTaxRegime')?.value || 'simple';
        setSkuFiscalNumber('skuFiscalPisOutput', regime === 'presumed' ? 3.65 : regime === 'real' ? 9.25 : null);
      }}
      ['skuFiscalIcmsOutput','skuFiscalDestinationIcms','skuFiscalPisOutput'].forEach(id => {{
        const node = financeField(id); if (node) node.readOnly = automatic;
      }});
    }}
    function openFinanceSkuModal(skuOrSkus) {{
      const skus = Array.isArray(skuOrSkus) ? skuOrSkus.filter(Boolean) : [skuOrSkus].filter(Boolean);
      if (!skus.length) return;
      const sku = skus[0];
      const item = financeSkuItems().find(row => String(row.sku || '').trim() === sku) || {{sku}};
      const profile = (financeProfile.fiscalBySku || {{}})[sku] || {{}};
      activeFinanceSku = sku;
      activeFinanceSkus = skus;
      activeFinanceExpected = Object.fromEntries(skus.map(key => [key, {{
        cost: Object.prototype.hasOwnProperty.call(financeProfile.costBySku || {{}}, key) ? financeProfile.costBySku[key] : null,
        fiscal: (financeProfile.fiscalBySku || {{}})[key] || null
      }}]));
      const bulk = skus.length > 1;
      activeFinanceBulk = bulk;
      activeFinanceDirty = new Set();
      financeField('financeSkuModalTitle').textContent = bulk ? `Editar ${{skus.length}} produtos` : `Editar ${{sku}}`;
      financeField('financeSkuModalSubtitle').textContent = bulk ? 'Preencha somente os campos que deseja alterar. Campos vazios ou “Não alterar” preservam os valores individuais de cada SKU.' : `${{item.code || 'Sem MLB'}} · ${{item.title || 'Produto sem título'}}`;
      financeField('financeSkuModalSave').textContent = bulk ? `Salvar em ${{skus.length}} produtos` : 'Salvar produto';
      financeField('skuFiscalTaxRegime').value = ['real','presumed','simple'].includes(profile.taxRegime) ? profile.taxRegime : 'simple';
      setSkuFiscalNumber('skuFiscalCost', Object.prototype.hasOwnProperty.call(financeProfile.costBySku || {{}}, sku) ? financeProfile.costBySku[sku] : null);
      setSkuFiscalNumber('skuPromotionMinimumMargin', profile.promotionMinimumMargin);
      setSkuFiscalNumber('skuFiscalSimpleTax', profile.simpleTaxRate);
      setSkuFiscalNumber('skuFiscalFlexCost', profile.flexCarrierCost);
      financeField('skuFiscalOrigin').value = profile.productOrigin || 'unknown';
      financeField('skuFiscalOriginState').value = profile.originState || '';
      financeField('skuFiscalCostBasis').value = profile.costBasis === 'net' ? 'net' : 'gross';
      financeField('skuFiscalEvidence').value = profile.evidenceStatus || 'pending';
      financeField('skuFiscalCalculationMode').value = profile.calculationMode === 'automatic' ? 'automatic' : 'manual';
      financeField('skuFiscalDestinationState').value = profile.destinationState || '';
      financeField('skuFiscalSaleType').value = profile.saleType === 'b2b' ? 'b2b' : 'b2c';
      setSkuFiscalNumber('skuFiscalIpiInput', profile.ipiInputRate);
      setSkuFiscalNumber('skuFiscalIcmsInput', profile.icmsInputRate);
      setSkuFiscalNumber('skuFiscalPisInput', profile.pisCofinsInputRate);
      setSkuFiscalNumber('skuFiscalIpiOutput', profile.ipiOutputRate);
      setSkuFiscalNumber('skuFiscalIcmsOutput', profile.icmsOutputRate);
      setSkuFiscalNumber('skuFiscalPisOutput', profile.pisCofinsOutputRate);
      setSkuFiscalNumber('skuFiscalPresumedRate', profile.presumedTaxRate);
      financeField('skuFiscalDifal').value = profile.difalStatus || 'pending';
      setSkuFiscalNumber('skuFiscalDestinationIcms', profile.destinationIcmsRate);
      financeField('skuFiscalFreightCredit').value = profile.freightCreditEnabled === true ? 'enabled' : 'disabled';
      setSkuFiscalNumber('skuFiscalFreightIcms', profile.freightIcmsCreditRate);
      financeField('skuFiscalStDecision').value = profile.icmsStDecision || 'unknown';
      document.querySelectorAll('#financeSkuModal select[id^="skuFiscal"]').forEach(node => {{
        const placeholder = node.querySelector('option[value="__unchanged__"]');
        if (bulk) {{
          if (!placeholder) node.add(new Option('Não alterar', '__unchanged__'), 0);
          node.value = '__unchanged__';
        }} else if (placeholder) placeholder.remove();
      }});
      if (bulk) document.querySelectorAll('#financeSkuModal input[id^="skuFiscal"],#skuPromotionMinimumMargin').forEach(node => {{ node.value = ''; }});
      syncSkuFiscalVisibility();
      syncSkuFiscalAutomaticFields();
      financeField('financeSkuModal').classList.add('open');
      financeField('financeSkuModal').setAttribute('aria-hidden', 'false');
    }}
    function closeFinanceSkuModal() {{
      activeFinanceSku = '';
      activeFinanceSkus = [];
      activeFinanceExpected = {{}};
      activeFinanceBulk = false;
      activeFinanceDirty = new Set();
      financeField('financeSkuModal').classList.remove('open');
      financeField('financeSkuModal').setAttribute('aria-hidden', 'true');
    }}
    async function persistFinanceProfile(successMessage, skuChanges) {{
      const response = await fetch('/api/finance-profile', {{method:'POST', credentials:'same-origin', headers:{{'Content-Type':'application/json'}}, body:JSON.stringify({{skuChanges}})}});
      const payload = await response.json();
      if (!response.ok || !payload.ok) throw new Error(payload.error || 'Não foi possível salvar.');
      const stored = payload.profile;
      if (!stored || typeof stored !== 'object') throw new Error('O servidor não confirmou a leitura dos dados salvos.');
      financeProfile = {{...financeProfile, ...stored, costBySku:stored.costBySku || {{}}, costByKey:stored.costByKey || {{}}, fiscalProfile:stored.fiscalProfile || {{}}, fiscalBySku:stored.fiscalBySku || {{}}}};
      renderTable();
      if (promotionGuideItem) renderPromotionGuide();
      financeSetStatus(successMessage, 'success');
    }}
    async function saveFinanceSku() {{
      const skus = activeFinanceSkus.length ? [...activeFinanceSkus] : activeFinanceSku ? [activeFinanceSku] : [];
      if (!skus.length) return;
      const cost = skuFiscalOptionalNumber('skuFiscalCost');
      const difalStatus = financeField('skuFiscalDifal').value;
      const profile = {{
        taxRegime:financeField('skuFiscalTaxRegime').value,
        promotionMinimumMargin:skuFiscalOptionalNumber('skuPromotionMinimumMargin'),
        simpleTaxRate:skuFiscalOptionalNumber('skuFiscalSimpleTax'),
        flexCarrierCost:skuFiscalOptionalNumber('skuFiscalFlexCost'),
        productOrigin:financeField('skuFiscalOrigin').value, originState:financeField('skuFiscalOriginState').value,
        costBasis:financeField('skuFiscalCostBasis').value, evidenceStatus:financeField('skuFiscalEvidence').value,
        calculationMode:financeField('skuFiscalCalculationMode').value, destinationState:financeField('skuFiscalDestinationState').value,
        saleType:financeField('skuFiscalSaleType').value,
        ipiInputRate:skuFiscalOptionalNumber('skuFiscalIpiInput'), icmsInputRate:skuFiscalOptionalNumber('skuFiscalIcmsInput'), pisCofinsInputRate:skuFiscalOptionalNumber('skuFiscalPisInput'),
        ipiOutputRate:skuFiscalOptionalNumber('skuFiscalIpiOutput'), icmsOutputRate:skuFiscalOptionalNumber('skuFiscalIcmsOutput'), pisCofinsOutputRate:skuFiscalOptionalNumber('skuFiscalPisOutput'),
        presumedTaxRate:skuFiscalOptionalNumber('skuFiscalPresumedRate'), difalStatus, difalEnabled:difalStatus === 'enabled' ? true : difalStatus === 'disabled' ? false : null,
        destinationIcmsRate:skuFiscalOptionalNumber('skuFiscalDestinationIcms'),
        freightCreditEnabled:financeField('skuFiscalFreightCredit').value === 'enabled',
        freightIcmsCreditRate:skuFiscalOptionalNumber('skuFiscalFreightIcms'), icmsStDecision:financeField('skuFiscalStDecision').value
      }};
      const fieldMap = {{skuPromotionMinimumMargin:'promotionMinimumMargin',skuFiscalTaxRegime:'taxRegime',skuFiscalSimpleTax:'simpleTaxRate',skuFiscalFlexCost:'flexCarrierCost',
        skuFiscalOrigin:'productOrigin',skuFiscalOriginState:'originState',skuFiscalCostBasis:'costBasis',skuFiscalEvidence:'evidenceStatus',
        skuFiscalCalculationMode:'calculationMode',skuFiscalDestinationState:'destinationState',skuFiscalSaleType:'saleType',
        skuFiscalIpiInput:'ipiInputRate',skuFiscalIcmsInput:'icmsInputRate',skuFiscalPisInput:'pisCofinsInputRate',
        skuFiscalIpiOutput:'ipiOutputRate',skuFiscalIcmsOutput:'icmsOutputRate',skuFiscalPisOutput:'pisCofinsOutputRate',
        skuFiscalPresumedRate:'presumedTaxRate',skuFiscalDifal:'difalStatus',skuFiscalDestinationIcms:'destinationIcmsRate',
        skuFiscalFreightCredit:'freightCreditEnabled',skuFiscalFreightIcms:'freightIcmsCreditRate',skuFiscalStDecision:'icmsStDecision'}};
      const fiscalPatch = {{}};
      if (activeFinanceBulk) {{
        activeFinanceDirty.forEach(id => {{ if (fieldMap[id]) fiscalPatch[fieldMap[id]] = profile[fieldMap[id]]; }});
        if (activeFinanceDirty.has('skuFiscalDifal')) fiscalPatch.difalEnabled = profile.difalEnabled;
        if (!activeFinanceDirty.has('skuFiscalCost') && !Object.keys(fiscalPatch).length) {{
          financeSetStatus('Preencha ao menos um campo para aplicar aos SKUs selecionados.', 'error'); return;
        }}
      }}
      const skuChanges = skus.map(sku => activeFinanceBulk ? {{sku, fiscalPatch:{{...fiscalPatch}},
        ...(activeFinanceDirty.has('skuFiscalCost') ? {{cost, expectedCost:activeFinanceExpected[sku]?.cost ?? null}} : {{}}),
        expectedFiscal:activeFinanceExpected[sku]?.fiscal ?? null}} : {{sku, cost, fiscal:{{...profile}},
        expectedCost: activeFinanceExpected[sku]?.cost ?? null,
        expectedFiscal: activeFinanceExpected[sku]?.fiscal ?? null}});
      financeField('financeSkuModalSave').disabled = true;
      try {{
        await persistFinanceProfile(skus.length > 1 ? `${{skus.length}} produtos salvos.` : `Produto ${{skus[0]}} salvo.`, skuChanges);
        skus.forEach(sku => selectedFinanceSkus.delete(sku));
        closeFinanceSkuModal(); renderFinanceRows();
      }}
      catch (error) {{ financeSetStatus(error.message || String(error), 'error'); }}
      finally {{ financeField('financeSkuModalSave').disabled = false; }}
    }}
    async function loadFinanceProfile() {{
      if (financeLoaded) return;
      financeSetStatus('Carregando cadastro financeiro...');
      try {{
        const response = await fetch('/api/finance-profile', {{credentials:'same-origin'}});
        const payload = await response.json();
        if (!response.ok || !payload.ok) throw new Error(payload.error || 'Não foi possível carregar os dados.');
        const stored = payload.profile || payload;
        financeProfile = {{...financeProfile, ...stored, costBySku:stored.costBySku || {{}}, costByKey:stored.costByKey || {{}}, fiscalProfile:stored.fiscalProfile || {{}}, fiscalBySku:stored.fiscalBySku || {{}}}};
        financeLoaded = true;
        renderTable();
        fillFinanceForm();
        if (promotionGuideItem) renderPromotionGuide();
        financeSetStatus('Cadastro carregado.');
      }} catch (error) {{ financeSetStatus(error.message || String(error), 'error'); }}
    }}
    function actionClass(action) {{ return (action || '').split(' ')[0].replace('/', ''); }}
    function abcClass(value) {{ return `abc abc${{value || 'C'}}`; }}
    const abcMetricLabels = {{
      units: 'unidades vendidas',
      totalRevenue: 'faturamento',
      investment: 'investimento'
    }};
    const sortKeys = {{
      sku: item => item.sku || '',
      code: item => item.code || '',
      price: item => item.currentPrice || item.lastPrice || 0,
      orders: item => item.orders || 0,
      units: item => item.units || 0,
      revenue: item => item.totalRevenue || 0,
      adsRevenue: item => item.adsRevenue || 0,
      investment: item => item.investment || 0,
      cpc: item => item.cpc || 0,
      ctr: item => item.ctr || 0,
      cvr: item => item.cvr || 0,
      tacos: item => item.tacos || 0,
      roas: item => item.roas || 0,
      decision: item => item.action || ''
    }};
    function sortable(label, key) {{
      const active = sortState.key === key ? (sortState.direction === 1 ? ' ▲' : sortState.direction === -1 ? ' ▼' : '') : ' ↕';
      return `<button class="sortbtn" type="button" data-sort="${{key}}">${{label}}${{active}}</button>`;
    }}
    function copyButton(value, label) {{
      const safe = String(value || '').replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
      return value ? `<button class="copybtn" type="button" data-copy="${{safe}}" title="Copiar ${{label}}">⧉</button>` : '';
    }}
    function escapeCell(value) {{
      return String(value ?? '')
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;');
    }}
    function currentOfferPrice(item) {{
      if (item.priceStatus === 'pending_legacy_quote') return 0;
      return Number(item.currentPrice || item.lastPrice || 0);
    }}
    function priceAboveAverageRatio(item) {{
      const current = currentOfferPrice(item);
      const avg = Number(item.avgSalePrice || 0);
      if (!(current > 0) || !(avg > 0)) return 0;
      return (current / avg) - 1;
    }}
    function hasPriceAboveAverage(item, threshold = 0.05) {{
      return priceAboveAverageRatio(item) > threshold;
    }}
    function priceMetaLine(item, avgLabel = 'media vendida') {{
      const avg = Number(item.avgSalePrice || 0);
      if (!(avg > 0)) return '';
      const ratio = priceAboveAverageRatio(item);
      const above = ratio > 0;
      const diffText = above
        ? ` (+${{(ratio * 100).toLocaleString('pt-BR', {{minimumFractionDigits:1, maximumFractionDigits:1}})}}%)`
        : '';
      const cls = above ? 'price-above-avg' : 'muted';
      return `<div class="${{cls}}">${{avgLabel}}: ${{brl(avg)}}${{above ? diffText : ''}}</div>`;
    }}
    function historicalGrossProfitHtml(item) {{
      if (!financeLoaded) return '';
      const finance = promotionSkuFinance(item);
      if (item.skuIsReference) {{
        const skus = Array.isArray(item.variationSkus) ? item.variationSkus : [];
        const costs = skus.map(sku => promotionSkuFinance({{...item, sku, skuIsReference:false}}));
        if (skus.length < 2 || costs.some(entry => !entry.hasCost) ||
            costs.some(entry => Math.abs(entry.cost - costs[0].cost) > 0.005))
          return '<div class="muted">Margem por variação: N/D · vendas consolidadas no MLB e custos distintos ou incompletos.</div>';
        if (item.salesCoverageComplete === false) return '<div class="muted">Margem: N/D · vendas do período incompletas.</div>';
        const current = currentOfferPrice(item);
        const avg = Number(item.avgSalePrice || 0);
        const last = Number(item.lastSalePrice || 0);
        const grossLine = (label, price) => price > 0
          ? `<div class="muted">${{label}}: ${{brl(price - costs[0].cost)}} · ${{((price - costs[0].cost) / price * 100).toLocaleString('pt-BR', {{minimumFractionDigits:2, maximumFractionDigits:2}})}}%</div>`
          : `<div class="muted">${{label}}: N/D</div>`;
        return grossLine('Lucro/margem bruta no preço atual do MLB', current)
          + grossLine('Lucro/margem bruta média do MLB', avg) + grossLine('Lucro/margem bruta na última venda', last)
          + '<div class="muted">Todos os SKUs têm o mesmo custo cadastrado; antes de tarifa, frete, tributos e Ads.</div>';
      }}
      if (!finance.hasCost) return '<div class="muted">Margem bruta: N/D · custo deste SKU não cadastrado.</div>';
      if (item.salesCoverageComplete === false) return '<div class="muted">Lucro por SKU: N/D · vendas do período incompletas.</div>';
      const current = currentOfferPrice(item);
      const average = Number(item.avgSalePrice || 0);
      const last = Number(item.lastSalePrice || 0);
      const gross = price => Number.isFinite(price) && price > 0
        ? `${{brl(price - finance.cost)}} · ${{((price - finance.cost) / price * 100).toLocaleString('pt-BR', {{minimumFractionDigits:2, maximumFractionDigits:2}})}}%`
        : 'N/D';
      return `<div class="muted">Lucro/margem bruta no preço atual: ${{gross(current)}}</div><div class="muted">Lucro/margem bruta média/un.: ${{gross(average)}}</div><div class="muted">Lucro/margem bruta na última venda: ${{gross(last)}}</div><div class="muted">Preço − custo cadastrado; antes de tarifa, frete, tributos e Ads.</div>`;
    }}
    function itemSearchText(item, viewMode = null) {{
      const includeCampaign = viewMode === null || viewMode === 'campaign';
      const ownText = [
        item.sku,
        item.code,
        item.allCodes,
        item.title,
        ...(includeCampaign ? [item.campaign, item.allCampaigns, item.adsCampaigns, item.campaignStatus] : []),
        item.familyId,
        item.familyName,
        item.userProductId,
        item.userProductName,
        item.catalogProductId,
        item.conditionLabel,
        item.catalogLabel,
        item.action,
        item.alertText
      ].filter(Boolean).join(' ');
      const childText = (item.children || []).map(child => [
        child.sku, child.code, child.title,
        ...(includeCampaign ? [child.campaign, child.adsCampaigns, child.campaignStatus] : []),
        child.familyId, child.familyName, child.userProductId, child.userProductName,
        child.catalogProductId, child.conditionLabel, child.catalogLabel
      ].filter(Boolean).join(' ')).join(' ');
      return `${{ownText}} ${{childText}}`.toLowerCase();
    }}
    function applyTableZoom() {{
      const table = document.querySelector('#table .ops-table');
      if (table) table.style.zoom = String(tableZoom);
      const label = document.getElementById('tableZoomValue');
      if (label) label.textContent = `${{Math.round(tableZoom * 100)}}%`;
    }}
    function setTableZoom(value, persist = true) {{
      tableZoom = Math.max(.65, Math.min(1.15, Number(value) || 1));
      if (persist) {{
        try {{ localStorage.setItem('dashboardAdsTableZoom', String(tableZoom)); }} catch (error) {{}}
      }}
      applyTableZoom();
    }}
    function stepTableZoom(direction) {{
      const steps = [.65, .75, .85, 1, 1.15];
      const currentIndex = steps.reduce((best, value, index) => Math.abs(value - tableZoom) < Math.abs(steps[best] - tableZoom) ? index : best, 0);
      setTableZoom(steps[Math.max(0, Math.min(steps.length - 1, currentIndex + direction))]);
    }}
    function fitTableToWidth() {{
      const frame = document.getElementById('table');
      const table = frame ? frame.querySelector('.ops-table') : null;
      if (!frame || !table) return;
      table.style.zoom = '1';
      requestAnimationFrame(() => setTableZoom(Math.min(1, (frame.clientWidth - 4) / Math.max(table.scrollWidth, 1))));
    }}
    function crc32(text) {{
      let table = crc32.table;
      if (!table) {{
        table = crc32.table = Array.from({{ length:256 }}, (_, index) => {{
          let value = index;
          for (let bit = 0; bit < 8; bit++) value = value & 1 ? 0xedb88320 ^ (value >>> 1) : value >>> 1;
          return value >>> 0;
        }});
      }}
      let crc = -1;
      for (let i = 0; i < text.length; i++) crc = (crc >>> 8) ^ table[(crc ^ text.charCodeAt(i)) & 0xff];
      return (crc ^ -1) >>> 0;
    }}
    function dosDateTime(date) {{
      const time = (date.getHours() << 11) | (date.getMinutes() << 5) | Math.floor(date.getSeconds() / 2);
      const day = ((date.getFullYear() - 1980) << 9) | ((date.getMonth() + 1) << 5) | date.getDate();
      return {{ time, day }};
    }}
    function u16(value) {{ return String.fromCharCode(value & 0xff, (value >>> 8) & 0xff); }}
    function u32(value) {{ return String.fromCharCode(value & 0xff, (value >>> 8) & 0xff, (value >>> 16) & 0xff, (value >>> 24) & 0xff); }}
    function zipStore(files) {{
      const now = dosDateTime(new Date());
      let offset = 0;
      const local = [];
      const central = [];
      files.forEach(file => {{
        const name = unescape(encodeURIComponent(file.name));
        const content = unescape(encodeURIComponent(file.content));
        const crc = crc32(content);
        local.push('PK\\x03\\x04' + u16(20) + u16(0) + u16(0) + u16(now.time) + u16(now.day) + u32(crc) + u32(content.length) + u32(content.length) + u16(name.length) + u16(0) + name + content);
        central.push('PK\\x01\\x02' + u16(20) + u16(20) + u16(0) + u16(0) + u16(now.time) + u16(now.day) + u32(crc) + u32(content.length) + u32(content.length) + u16(name.length) + u16(0) + u16(0) + u16(0) + u16(0) + u32(0) + u32(offset) + name);
        offset += 30 + name.length + content.length;
      }});
      const centralText = central.join('');
      return local.join('') + centralText + 'PK\\x05\\x06' + u16(0) + u16(0) + u16(files.length) + u16(files.length) + u32(centralText.length) + u32(offset) + u16(0);
    }}
    function columnName(index) {{
      let name = '';
      let value = index + 1;
      while (value > 0) {{
        const mod = (value - 1) % 26;
        name = String.fromCharCode(65 + mod) + name;
        value = Math.floor((value - mod) / 26);
      }}
      return name;
    }}
    function xlsxCell(value, rowIndex, columnIndex, style = 0) {{
      const ref = `${{columnName(columnIndex)}}${{rowIndex + 1}}`;
      const styleAttr = style ? ` s="${{style}}"` : '';
      if (typeof value === 'number' && Number.isFinite(value)) {{
        return `<c r="${{ref}}"${{styleAttr}}><v>${{value}}</v></c>`;
      }}
      const safe = escapeCell(value);
      return `<c r="${{ref}}" t="inlineStr"${{styleAttr}}><is><t>${{safe}}</t></is></c>`;
    }}
    function makeXlsxBlob(sheetRows) {{
      const sheetData = sheetRows.map((row, rowIndex) => `<row r="${{rowIndex + 1}}">${{row.map((cell, colIndex) => xlsxCell(cell.value, rowIndex, colIndex, cell.style || 0)).join('')}}</row>`).join('');
      const worksheet = `<?xml version="1.0" encoding="UTF-8" standalone="yes"?><worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetViews><sheetView workbookViewId="0"><pane ySplit="4" topLeftCell="A5" activePane="bottomLeft" state="frozen"/></sheetView></sheetViews><cols>${{Array.from({{ length:19 }}, (_, i) => `<col min="${{i + 1}}" max="${{i + 1}}" width="${{[14,24,52,12,10,14,12,18,14,18,18,18,10,10,10,10,10,34,18][i]}}" customWidth="1"/>`).join('')}}</cols><sheetData>${{sheetData}}</sheetData></worksheet>`;
      const files = [
        {{ name:'[Content_Types].xml', content:'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Default Extension="xml" ContentType="application/xml"/><Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/><Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/><Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/></Types>' }},
        {{ name:'_rels/.rels', content:'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/></Relationships>' }},
        {{ name:'xl/workbook.xml', content:'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"><sheets><sheet name="Vendas ABC" sheetId="1" r:id="rId1"/></sheets></workbook>' }},
        {{ name:'xl/_rels/workbook.xml.rels', content:'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/><Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/></Relationships>' }},
        {{ name:'xl/styles.xml', content:'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><numFmts count="1"><numFmt numFmtId="164" formatCode="R$ #,##0.00"/></numFmts><fonts count="3"><font><sz val="11"/><name val="Arial"/></font><font><b/><sz val="12"/><color rgb="FFFFFFFF"/><name val="Arial"/></font><font><b/><sz val="11"/><color rgb="FF0C5132"/><name val="Arial"/></font></fonts><fills count="4"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill><fill><patternFill patternType="solid"><fgColor rgb="FF17324D"/></patternFill></fill><fill><patternFill patternType="solid"><fgColor rgb="FFDFF3E7"/></patternFill></fill></fills><borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders><cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs><cellXfs count="8"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/><xf numFmtId="0" fontId="1" fillId="2" borderId="0" xfId="0" applyFont="1" applyFill="1"/><xf numFmtId="0" fontId="2" fillId="3" borderId="0" xfId="0" applyFont="1" applyFill="1"/><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0" applyAlignment="1"><alignment horizontal="right"/></xf><xf numFmtId="3" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyAlignment="1"><alignment horizontal="right"/></xf><xf numFmtId="164" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyAlignment="1"><alignment horizontal="right"/></xf><xf numFmtId="10" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyAlignment="1"><alignment horizontal="right"/></xf><xf numFmtId="4" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1" applyAlignment="1"><alignment horizontal="right"/></xf></cellXfs><cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>' }},
        {{ name:'xl/worksheets/sheet1.xml', content:worksheet }}
      ];
      const zip = zipStore(files);
      const bytes = Uint8Array.from(zip, char => char.charCodeAt(0));
      return new Blob([bytes], {{ type:'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' }});
    }}
    function abcSourceRows() {{
      const source = DATA.items || DATA.decisionItems || [];
      if (abcMode === 'hybrid') {{
        return splitHybrid(source).map(group => {{
          const summary = productParentSummary(group.children);
          const first = group.children[0];
          if (group.kind === 'family') {{
            return {{
              ...first, ...summary,
              familyId: group.familyId,
              familyName: group.familyName,
              code: group.familyId,
              allCodes: group.children.map(item => item.code).filter(Boolean).join(', '),
              title: group.familyName || `Familia ${{group.familyId}}`,
              groupDetail: `Família · ${{new Set(group.children.map(item => item.userProductId).filter(Boolean)).size}} variação(ões) · ${{group.children.length}} anúncio(s)`
            }};
          }}
          if (group.kind === 'variation') {{
            return {{
              ...first, ...summary,
              userProductId: group.parentId,
              code: group.parentId,
              allCodes: group.children.map(item => item.code).filter(Boolean).join(', '),
              title: first.userProductName || `Variação ${{group.parentId}}`,
              groupDetail: `Variação/MLBU sem família · ${{group.children.length}} anúncio(s)`
            }};
          }}
          if (group.kind === 'sku') {{
            return {{
              ...first, ...summary,
              sku: group.sku,
              code: group.sku,
              allCodes: group.children.map(item => item.code).filter(Boolean).join(', '),
              title: first.title || `SKU ${{group.sku}}`,
              groupDetail: `SKU sem família, MLBU ou MLB · ${{group.children.length}} registro(s)`
            }};
          }}
          return {{ ...first, ...summary, groupDetail: 'MLB antigo ou anúncio sem família/MLBU' }};
        }});
      }}
      if (abcMode === 'family') {{
        return splitByFamily(source).map(group => {{
          const summary = productParentSummary(group.children);
          const familyId = group.familyId || '';
          const familyName = group.familyName || '';
          return {{
            ...summary,
            familyId,
            familyName,
            code: familyId || group.children[0].code || '',
            allCodes: group.children.map(item => item.code).filter(Boolean).join(', '),
            title: familyName || (familyId ? `Familia ${{familyId}}` : group.children[0].title || 'Familia nao informada'),
            groupDetail: `${{new Set(group.children.map(item => item.userProductId).filter(Boolean)).size}} variacao(oes) · ${{group.children.length}} anuncio(s)`
          }};
        }});
      }}
      if (abcMode === 'variation') {{
        return splitByMlbu(source).map(group => {{
          const summary = productParentSummary(group.children);
          const first = group.children[0];
          const parentId = group.parentId || first.code || '';
          return {{
            ...summary,
            familyId: first.familyId || '',
            familyName: first.familyName || '',
            userProductId: group.parentId || '',
            userProductName: first.userProductName || '',
            code: parentId,
            allCodes: group.children.map(item => item.code).filter(Boolean).join(', '),
            title: first.userProductName || (group.parentId ? `Variacao ${{group.parentId}}` : first.title || ''),
            groupDetail: `${{group.children.length}} anuncio(s) nesta variacao`
          }};
        }});
      }}
      return abcMode === 'sku' ? DATA.skuAds : DATA.decisionItems;
    }}
    function abcRows() {{
      const rows = abcSourceRows();
      const total = rows.reduce((sum, item) => sum + (item[abcMetric] || 0), 0);
      let cumulative = 0;
      return [...rows]
        .sort((a,b) => abcDirection === 'desc' ? (b[abcMetric] || 0) - (a[abcMetric] || 0) : (a[abcMetric] || 0) - (b[abcMetric] || 0))
        .map((item, index) => {{
          const value = item[abcMetric] || 0;
          cumulative += value;
          const share = total ? value / total : 0;
          const cumulativeShare = total ? cumulative / total : 0;
          return {{
            ...item,
            abcRank: index + 1,
            abcValue: value,
            abcShare: share,
            abcCumulativeShare: cumulativeShare,
            abcClassValue: cumulativeShare <= .80 ? 'A' : cumulativeShare <= .95 ? 'B' : 'C'
          }};
        }});
    }}
    function productRowsForExport() {{
      const rows = DATA.items || DATA.decisionItems;
      const total = rows.reduce((sum, item) => sum + (item[abcMetric] || 0), 0);
      let cumulative = 0;
      return [...rows]
        .sort((a,b) => abcDirection === 'desc' ? (b[abcMetric] || 0) - (a[abcMetric] || 0) : (a[abcMetric] || 0) - (b[abcMetric] || 0))
        .map((item, index) => {{
          const value = item[abcMetric] || 0;
          cumulative += value;
          const cumulativeShare = total ? cumulative / total : 0;
          return {{
            ...item,
            exportRank: index + 1,
            exportClassValue: cumulativeShare <= .80 ? 'A' : cumulativeShare <= .95 ? 'B' : 'C'
          }};
        }});
    }}
    function metricValue(value) {{
      return abcMetric === 'units' ? num(value || 0) : brl(value || 0);
    }}
    function bindCopyButtons() {{
      document.querySelectorAll('[data-copy]').forEach(button => {{
        if (button.dataset.bound === '1') return;
        button.dataset.bound = '1';
        button.addEventListener('click', async () => {{
          const value = button.dataset.copy;
          try {{
            await navigator.clipboard.writeText(value);
            const old = button.textContent;
            button.textContent = 'OK';
            setTimeout(() => button.textContent = old, 900);
          }} catch (error) {{
            const input = document.createElement('textarea');
            input.value = value;
            document.body.appendChild(input);
            input.select();
            document.execCommand('copy');
            input.remove();
            const old = button.textContent;
            button.textContent = 'OK';
            setTimeout(() => button.textContent = old, 900);
          }}
        }});
      }});
    }}
    function renderAbc() {{
      const searchInput = document.getElementById('abcSearch');
      const q = searchInput ? searchInput.value.toLowerCase() : '';
      const rows = abcRows().filter(item => itemSearchText(item).includes(q));
      const groupLabel = abcMode === 'hybrid' ? 'Híbrido' : abcMode === 'family' ? 'Familia' : abcMode === 'variation' ? 'Variacao/MLBU' : 'Anuncio';
      const total = rows.reduce((sum, item) => sum + item.abcValue, 0);
      const buckets = ['A','B','C'].map(label => {{
        const bucketRows = rows.filter(item => item.abcClassValue === label);
        const bucketValue = bucketRows.reduce((sum, item) => sum + item.abcValue, 0);
        return {{ label, count: bucketRows.length, value: bucketValue, share: total ? bucketValue / total : 0 }};
      }});
      document.getElementById('abcSummary').innerHTML = buckets.map(bucket => `<div class="abc-bucket">
        <span class="${{abcClass(bucket.label)}}">Classe ${{bucket.label}}</span>
        <strong>${{metricValue(bucket.value)}}</strong>
        <div class="muted">${{bucket.count}} itens - ${{pct(bucket.share)}} do total por ${{abcMetricLabels[abcMetric]}}</div>
        <div class="bar"><span style="width:${{Math.max(3, bucket.share * 100)}}%"></span></div>
      </div>`).join('');
      document.getElementById('abcTable').innerHTML = `<table class="abc-table">
        <colgroup>
          <col style="width:48px"><col style="width:62px"><col style="width:120px"><col style="width:260px"><col style="width:300px">
          <col style="width:120px"><col style="width:110px"><col style="width:110px"><col style="width:76px"><col style="width:120px"><col style="width:110px">
        </colgroup>
        <thead><tr>
          <th class="num">#</th><th>ABC</th><th>SKU</th><th>${{groupLabel}}</th><th>Titulo / composicao</th>
          <th class="num">${{abcMetricLabels[abcMetric]}}</th><th class="num">Participacao</th><th class="num">Acumulado</th>
          <th class="num">Unid.</th><th class="num">Faturamento</th><th class="num">Invest.</th>
        </tr></thead>
        <tbody>${{rows.map(item => `<tr>
          <td class="num">${{item.abcRank}}</td>
          <td><span class="${{abcClass(item.abcClassValue)}}">${{item.abcClassValue}}</span></td>
          <td><div class="copyline"><span class="code">${{item.sku || '(sem SKU)'}}</span>${{copyButton(item.sku, 'SKU')}}</div></td>
          <td><div class="copyline"><span class="code">${{item.code || item.allCodes || ''}}</span>${{copyButton(item.code || item.allCodes, groupLabel)}}</div></td>
          <td class="text-cell"><div class="title">${{item.title || ''}}</div>${{item.groupDetail ? `<div class="muted">${{item.groupDetail}}</div>` : ''}}</td>
          <td class="num">${{metricValue(item.abcValue)}}</td>
          <td class="num">${{pct(item.abcShare)}}</td>
          <td class="num">${{pct(item.abcCumulativeShare)}}</td>
          <td class="num">${{num(item.units || 0)}}</td>
          <td class="num">${{revenueText(item)}}</td>
          <td class="num">${{brl(item.investment || 0)}}</td>
        </tr>`).join('')}}</tbody>
      </table>`;
      bindCopyButtons();
    }}
    function exportSalesExcel() {{
      const rows = productRowsForExport();
      const generatedAt = new Date().toLocaleString('pt-BR');
      const totals = rows.reduce((acc, item) => {{
        acc.units += item.units || 0;
        acc.productRevenue += item.productRevenue || item.totalRevenue || 0;
        acc.adsRevenue += item.adsRevenue || 0;
        acc.totalRevenue += item.totalRevenue || 0;
        acc.investment += item.investment || 0;
        return acc;
      }}, {{ units:0, productRevenue:0, adsRevenue:0, totalRevenue:0, investment:0 }});
      const headers = [
        'SKU',
        'Rotulos de Linha',
        'Titulo',
        'Ranking ABC',
        'Classe ABC',
        'Unidades vendidas',
        'Unidades %',
        'Receita por produtos (BRL)',
        'Receita por produtos %',
        'Receita por vendas indiretas',
        'Receita por vendas totais',
        'Investimento (Moeda local)',
        'CTR',
        'CVR',
        'ACOS',
        'TACOS',
        'ROAS',
        'Campanha',
        'Decisao'
      ];
      const body = rows.map(item => {{
        const productRevenue = item.productRevenue || item.totalRevenue || 0;
        const totalRevenue = item.totalRevenue || productRevenue;
        const adsRevenue = item.adsRevenue || 0;
        const investment = item.investment || 0;
        return [
          item.sku || '',
          item.allCodes || item.code || '',
          item.title || '',
          item.exportRank || '',
          item.exportClassValue || '',
          item.units || 0,
          totals.units ? (item.units || 0) / totals.units : 0,
          productRevenue,
          totals.productRevenue ? productRevenue / totals.productRevenue : 0,
          adsRevenue,
          totalRevenue,
          investment,
          item.ctr || 0,
          item.cvr || 0,
          adsRevenue ? investment / adsRevenue : 0,
          totalRevenue ? investment / totalRevenue : 0,
          investment ? adsRevenue / investment : 0,
          item.campaign || item.adsCampaigns || '',
          item.action || ''
        ];
      }});
      const titleRow = [{{ value:'Relatorio de vendas Mercado Livre - Curva ABC', style:1 }}];
      while (titleRow.length < headers.length) titleRow.push({{ value:'', style:1 }});
      const subtitleRow = [{{ value:`Gerado em ${{generatedAt}} | Linha a linha por SKU e MLB | Ordenado por ${{abcMetricLabels[abcMetric]}}`, style:2 }}];
      while (subtitleRow.length < headers.length) subtitleRow.push({{ value:'', style:2 }});
      const totalRow = [
        'Total','','','','',
        totals.units, 1,
        totals.productRevenue, 1,
        totals.adsRevenue, totals.totalRevenue, totals.investment,
        '', '',
        totals.adsRevenue ? totals.investment / totals.adsRevenue : 0,
        totals.totalRevenue ? totals.investment / totals.totalRevenue : 0,
        totals.investment ? totals.adsRevenue / totals.investment : 0,
        '',''
      ].map(value => ({{ value, style:2 }}));
      const headerRow = headers.map(value => ({{ value, style:1 }}));
      const columnStyles = [0,0,0,4,0,4,6,5,6,5,5,5,6,6,6,6,7,0,0];
      const styledTotalRow = totalRow.map((cell, index) => ({{ ...cell, style: index >= 5 && index <= 16 ? columnStyles[index] : cell.style }}));
      const sheetRows = [titleRow, subtitleRow, styledTotalRow, headerRow].concat(body.map(row => row.map((value, index) => ({{ value, style:columnStyles[index] || 0 }}))));
      const blob = makeXlsxBlob(sheetRows);
      const link = document.createElement('a');
      const client = (DATA.kpis.clientName || 'cliente').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/(^-|-$)/g, '');
      link.href = URL.createObjectURL(blob);
      link.download = `relatorio-vendas-abc-${{client || 'cliente'}}.xlsx`;
      document.body.appendChild(link);
      link.click();
      URL.revokeObjectURL(link.href);
      link.remove();
    }}
    function downloadDashboardHtml() {{
      const source = '<!doctype html>\\n' + document.documentElement.outerHTML;
      const blob = new Blob([source], {{ type:'text/html;charset=utf-8' }});
      const link = document.createElement('a');
      const client = (DATA.kpis.clientName || 'cliente').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/(^-|-$)/g, '');
      link.href = URL.createObjectURL(blob);
      link.download = `dashboard-ads-mercado-livre-${{client || 'cliente'}}-com-dados.html`;
      document.body.appendChild(link);
      link.click();
      URL.revokeObjectURL(link.href);
      link.remove();
    }}
    function periodMetricFormat(key, value) {{
      if (value == null || !Number.isFinite(value)) return 'N/D';
      if (['revenue','adsRevenue','organicRevenue','investment','tacosBaseRevenue','investmentNoAdsSales','price','returnsAmount'].includes(key)) return brl(value);
      if (key === 'tacos') return pct(value);
      if (key === 'roas') return value.toLocaleString('pt-BR', {{maximumFractionDigits:2}}) + 'x';
      return num(value);
    }}
    function periodComparisonInline(key) {{
      const comparison = DATA.periodComparison;
      if (!comparison || !comparison.enabled || !key) return '';
      const metric = (comparison.metrics || {{}})[key];
      const period = comparison.period || {{}};
      const dates = `${{period.dateFrom || ''}} a ${{period.dateTo || ''}}`;
      if (!metric || metric.status === 'unavailable') return `<span class="kpi-secondary" title="${{safe(dates)}}">Comparação N/D — dados insuficientes</span>`;
      const delta = metric.change;
      const label = metric.status === 'zero_baseline' ? 'Sem base percentual (anterior zero)' : `${{delta > 0 ? '▲ +' : delta < 0 ? '▼ ' : '▬ '}}${{(delta * 100).toLocaleString('pt-BR', {{maximumFractionDigits:1}})}}%`;
      const lowerBetter = ['investment','tacos','adsNoSales','investmentNoAdsSales','returnsAmount','returnsOrdersCount','cancelledOrders'].includes(key);
      const color = !delta ? 'var(--muted)' : (delta > 0) !== lowerBetter ? '#087f5b' : '#c92a2a';
      return `<details class="kpi-secondary"><summary style="cursor:pointer;color:${{color}}">${{safe(label)}} vs. período comparado</summary><span>Anterior (${{safe(dates)}}): ${{safe(periodMetricFormat(key, metric.previous))}}</span></details>`;
    }}
    function renderKpis() {{
      const k = DATA.kpis;
      const summary = DATA.periodSummary || {{}};
      const offline = Boolean(DATA.meta?.offlineImport);
      const hasUnallocatedRevenue = offline && Number(DATA.meta.offlineImport.unallocatedRevenue || 0) > 0;
      const metricKeys = {{'Receita total':'revenue','Unidades vendidas':'units','Pedidos por item':'orders','Preço médio por unidade':'price','Visitas dos produtos':'visits','Vendas canceladas':'cancelledOrders','Devolucoes confirmadas':'returnsAmount','Pedidos devolvidos':'returnsOrdersCount','Receita atribuida ADS':'adsRevenue','Receita organica estimada':'organicRevenue','Investimento ADS':'investment','Base TACOS comercial':'tacosBaseRevenue','TACOS geral':'tacos','ROAS Ads':'roas','Investiu sem venda ADS':'adsNoSales','Valor sem venda ADS':'investmentNoAdsSales'}};
      document.getElementById('kpis').innerHTML = [
        ['Produtos analisados', num(k.products), ''],
        [hasUnallocatedRevenue ? 'Receita por MLB no XLSX' : 'Receita total', brl(k.revenue), 'good', offline ? 'Soma das receitas explicitamente vinculadas a anúncios no arquivo de vendas.' : ''],
        ...(hasUnallocatedRevenue ? [
          ['Receita sem MLB no XLSX', brl(Number(DATA.meta.offlineImport.unallocatedRevenue)), 'danger', 'Não atribuída a anúncio nem incluída nas taxas por MLB; confira pacotes e linhas sem identificação.']
        ] : []),
        ...(DATA.periodSummary ? [
          ['Unidades vendidas', periodMetricFormat('units', summary.units), ''],
          ['Pedidos por item', periodMetricFormat('orders', summary.orders), '', 'Soma por anúncio; não equivale a pedidos únicos da conta.'],
          ['Preço médio por unidade', periodMetricFormat('price', summary.price), ''],
          ['Visitas dos produtos', periodMetricFormat('visits', summary.visits), '', 'Visitas totais dos anúncios da conta pela fonte oficial. N/D quando falta cobertura.'],
          ['Vendas canceladas', periodMetricFormat('cancelledOrders', summary.cancelledOrders), '', 'Pedidos criados no período e atualmente cancelados. Devoluções são separadas.']
        ] : []),
        ...(k.returnsAvailable ? [
          ['Devolucoes confirmadas', `${{brl(k.returnsAmount || 0)}} · ${{pct(k.returnsRate || 0)}} da receita`, k.returnsAmount > 0 ? 'danger' : ''],
          ['Pedidos devolvidos', k.returnsOrdersAvailable
            ? `${{num(k.returnsOrdersCount || 0)}} de ${{num(k.returnsOrdersTotal || 0)}} · ${{pct(k.returnsOrdersRate || 0)}}`
            : `${{num(k.returnsOrdersCount || 0)}} pedidos confirmados`, k.returnsOrdersCount > 0 ? 'danger' : '']
        ] : []),
        ...(k.returnsObservedPartial && !k.returnsAvailable ? [
          ['Devolucoes observadas (parcial)', brl(k.returnsObservedAmount), 'danger', 'Valor observado nesta coleta; ha detalhe pendente. Nao e o total certificado.'],
          ['Pedidos devolvidos observados (parcial)', `${{num(k.returnsObservedOrdersCount)}} pedidos`, 'danger', 'Contagem observada nesta coleta; nao representa o total certificado.']
        ] : []),
        ['Receita atribuida ADS', brl(k.adsRevenue), ''],
        ['Receita organica estimada', brl(k.organicRevenue || 0), ''],
        ['Investimento ADS', brl(k.investment), ''],
        ['Base TACOS comercial', brl(k.tacosBaseRevenue || 0), ''],
        [hasUnallocatedRevenue ? 'TACOS sobre MLB identificado' : 'TACOS geral', pct(k.tacos), k.tacos > .03 ? 'danger' : 'good', hasUnallocatedRevenue ? 'Receita sem MLB não está no denominador; não é TACOS total da conta.' : ''],
        ['ROAS Ads', k.roas.toLocaleString('pt-BR', {{minimumFractionDigits:2, maximumFractionDigits:2}}) + 'x', '', k.investment > 0 ? `Faturamento total / investimento Ads: ${{(k.revenue / k.investment).toLocaleString('pt-BR', {{minimumFractionDigits:2, maximumFractionDigits:2}})}}x` : 'Faturamento total / investimento Ads: N/D'],
        ['Investiu sem venda ADS', num(k.adsNoSales), k.adsNoSales ? 'danger' : 'good'],
        ['Valor sem venda ADS', brl(k.investmentNoAdsSales), k.investmentNoAdsSales ? 'danger' : 'good']
      ].map(([label,value,cls,secondary]) => `<div class="card kpi ${{cls}}"><small>${{label}}</small><strong>${{value}}</strong>${{periodComparisonInline(metricKeys[label])}}${{secondary ? `<span class="kpi-secondary">${{secondary}}</span>` : ''}}</div>`).join('');
    }}
    function renderAlerts() {{
      const k = DATA.kpis;
      document.getElementById('alerts').innerHTML = `<table>
        <tr><th>Alerta</th><th class="num">Qtd.</th><th>Leitura</th></tr>
        <tr><td>Investimento sem venda atribuida no ADS</td><td class="num">${{k.adsNoSales}}</td><td>${{brl(k.investmentNoAdsSales)}} gastos sem venda atribuida.</td></tr>
        <tr><td>${{IS_OFFLINE ? 'Investimento sem linha de venda no XLSX' : 'Investimento em item sem venda total'}}</td><td class="num">${{k.adsOnlyNoTotalSales}}</td><td>${{IS_OFFLINE ? 'Ausência no arquivo não comprova venda zero na conta.' : 'Pode nao aparecer na planilha final atual.'}}</td></tr>
        <tr><td>TACOS acima de 3%</td><td class="num">${{k.tacosHigh}}</td><td>Acima da meta definida.</td></tr>
        <tr><td>Venda sem investimento</td><td class="num">${{k.salesNoAds}}</td><td>Possivel oportunidade, se margem permitir.</td></tr>
      </table>`;
    }}
    function row(item) {{
      return `<tr class="main-row">
        <td><div class="copyline"><span class="code">${{item.sku || '(sem SKU)'}}</span>${{copyButton(item.sku, 'SKU')}}</div><div class="muted">${{item.adCount ? item.adCount + ' anuncios' : ''}}</div></td>
        <td class="text-cell"><div class="copyline"><span class="code">${{item.allCodes || item.code}}</span>${{copyButton(item.allCodes || item.code, 'MLB')}}</div><div class="title">${{item.title || ''}}</div></td>
        <td><span class="${{abcClass(item.abcSku)}}">SKU ${{item.abcSku || 'C'}}</span><div class="muted"><span class="${{abcClass(item.abcCode)}}">MLB ${{item.abcCode || '-'}}</span></div></td>
        <td class="text-cell">${{item.campaign || item.adsCampaigns || ''}}<div class="muted">${{item.campaignStatus || ''}}</div>${{campaignConfigInline(item)}}</td>
        <td class="num">${{item.lastPrice ? brl(item.lastPrice) : '-'}}${{priceMetaLine(item, 'media')}}<div class="muted">${{item.priceMin && item.priceMax && item.priceMin !== item.priceMax ? 'menor/maior SKU: ' + brl(item.priceMin) + ' a ' + brl(item.priceMax) : (item.lastSaleDate ? 'ultima venda: ' + item.lastSaleDate : '')}}</div></td>
        <td class="num">${{num(item.units || 0)}}</td>
        <td class="num">${{revenueText(item)}}</td>
        <td class="num">${{brl(item.adsRevenue || 0)}}</td>
        <td class="num">${{brl(item.investment || 0)}}</td>
        <td class="num">${{brl(item.cpc || 0)}}<div class="muted">max ${{brl(item.maxCpc || 0)}}</div></td>
        <td class="num">${{ctrText(item)}}<div class="muted">${{item.ctrClass || ''}}</div></td>
        <td class="num">${{cvrText(item)}}<div class="muted">${{item.cvrClass || ''}}</div></td>
        <td class="num">${{tacosText(item)}}</td>
        <td class="num">${{(item.roas || 0).toLocaleString('pt-BR', {{minimumFractionDigits:2, maximumFractionDigits:2}})}}</td>
      </tr>
      <tr class="decision-row">
        <td colspan="14">
          <div class="decision-wrap">
            <span class="pill ${{actionClass(item.action)}}">${{item.action}}</span>
            <div class="decision-text"><b>Alertas:</b> ${{item.alertText || 'Sem alerta'}}<br><b>Leitura:</b> ${{item.recommendation || item.reason}}</div>
          </div>
        </td>
      </tr>`;
    }}
    function legacyRenderTable() {{
      const q = document.getElementById('search').value.toLowerCase();
      let rows = DATA[current].filter(item => itemSearchText(item).includes(q));
      if (sortState.key && sortState.direction !== 0) {{
        const getter = sortKeys[sortState.key];
        rows = [...rows].sort((a,b) => {{
          const av = getter(a);
          const bv = getter(b);
          if (typeof av === 'number' || typeof bv === 'number') {{
            return sortState.direction === 1 ? (bv - av) : (av - bv);
          }}
          return sortState.direction === 1
            ? String(bv).localeCompare(String(av), 'pt-BR')
            : String(av).localeCompare(String(bv), 'pt-BR');
        }});
      }}
      document.getElementById('tableTitle').textContent = titles[current] + ` (${{rows.length}})`;
      document.getElementById('table').innerHTML = `<table class="ops-table">
        <colgroup>
          <col style="width:110px"><col style="width:300px"><col style="width:86px"><col style="width:165px"><col style="width:120px"><col style="width:64px"><col style="width:108px">
          <col style="width:108px"><col style="width:96px"><col style="width:84px"><col style="width:78px"><col style="width:78px"><col style="width:78px"><col style="width:70px">
        </colgroup>
        <thead><tr>
          <th>${{sortable('SKU','sku')}}</th><th>${{sortable('Anuncio','code')}}</th><th>ABC</th><th>Campanha</th><th class="num">${{sortable('Preco','price')}}</th><th class="num">${{sortable('Unid.','units')}}</th><th class="num">${{sortable('Receita','revenue')}}</th>
          <th class="num">${{sortable('Receita ADS','adsRevenue')}}</th><th class="num">${{sortable('Invest.','investment')}}</th><th class="num">${{sortable('CPC','cpc')}}</th><th class="num">${{sortable('CTR','ctr')}}</th><th class="num">${{sortable('CVR','cvr')}}</th><th class="num">${{sortable('TACOS','tacos')}}</th><th class="num">${{sortable('ROAS','roas')}}</th>
        </tr></thead>
        <tbody>${{rows.map(row).join('')}}</tbody>
      </table>`;
      document.querySelectorAll('[data-copy]').forEach(button => {{
        if (button.dataset.bound === '1') return;
        button.dataset.bound = '1';
        button.addEventListener('click', async () => {{
          const value = button.dataset.copy;
          try {{
            await navigator.clipboard.writeText(value);
            const old = button.textContent;
            button.textContent = '✓';
            setTimeout(() => button.textContent = old, 900);
          }} catch (error) {{
            const input = document.createElement('textarea');
            input.value = value;
            document.body.appendChild(input);
            input.select();
            document.execCommand('copy');
            input.remove();
            const old = button.textContent;
            button.textContent = '✓';
            setTimeout(() => button.textContent = old, 900);
          }}
        }});
      }});
      document.querySelectorAll('[data-sort]').forEach(button => {{
        button.addEventListener('click', () => {{
          const key = button.dataset.sort;
          if (sortState.key !== key) {{
            sortState = {{ key, direction: 1 }};
          }} else if (sortState.direction === 1) {{
            sortState.direction = -1;
          }} else {{
            sortState = {{ key:null, direction:0 }};
          }}
          renderTable();
        }});
      }});
    }}
    function rowsByViewMode() {{
      if (currentViewMode === 'sku') return DATA.skuAds || [];
      if (currentViewMode === 'campaign') return DATA.campaignAds || [];
      return DATA.items || [];
    }}
    function advertisingState(item) {{
      // Group defaults and absence of status are not proof of termination.
      if (Array.isArray(item.children) && item.children.length) {{
        const states = item.children.map(advertisingState);
        if (states.includes('active')) return 'active';
        return states.every(state => state === 'ended') ? 'ended' : 'unknown';
      }}
      const status = String(item.campaignStatus || '').trim().toLowerCase();
      if (status === 'ativa' || status === 'ativa por sku') return 'active';
      if (status === 'encerrada' || status === 'deleted' || status === 'finished') return 'ended';
      return 'unknown';
    }}
    function matchesContext(item, context = currentContext) {{
      if (context === 'lowCtrAds') {{
        const children = Array.isArray(item.children) && item.children.length ? item.children : [item];
        return children.some(child => child.adsCtrAvailable === true && Number(child.impressions) >= 1000 && Number(child.ctr) < .03);
      }}
      if (context === 'active') return advertisingState(item) === 'active';
      if (context === 'ended') return advertisingState(item) === 'ended';
      if (context === 'unknownAds') return advertisingState(item) === 'unknown';
      if (context === 'noReturn') return (item.investment || 0) > 0 && (item.adsRevenue || 0) <= 0;
      if (context === 'highTacos') return (item.investment || 0) > 0 && (item.tacos || 0) > .03;
      if (context === 'adsDependency') return (item.adsDependencyRatio || 0) > .50;
      if (context === 'priceAboveAvg') return hasPriceAboveAverage(item, 0.05);
      if (context === 'attention') return !String(item.action || '').startsWith('Manter') || (item.alerts || []).length > 1;
      if (context === 'opportunity') return (item.units || 0) > 0 && (item.investment || 0) === 0;
      return true;
    }}
    function renderAlerts() {{
      const rows = rowsByViewMode();
      const stats = [
        ['Todos os itens', rows.length, 'Base completa da visao atual.'],
        ['Publicidade ativa confirmada', rows.filter(item => matchesContext(item, 'active')).length, 'Contagem somente dos status ativos confirmados; itens sem status aparecem separadamente.'],
        ['Publicidade encerrada confirmada', rows.filter(item => matchesContext(item, 'ended')).length, 'Somente encerramento explicito; ausencia, pausa e falta de campanha nao significam encerramento.'],
        ['Publicidade sem status confirmado', rows.filter(item => matchesContext(item, 'unknownAds')).length, 'Status indisponivel ou insuficiente. Nao implica anuncio encerrado.'],
        ['Gasto sem retorno ADS', rows.filter(item => matchesContext(item, 'noReturn')).length, 'Houve gasto, mas nao houve receita ADS atribuida.'],
        ...(IS_OFFLINE ? [['CTR Ads abaixo de 3% (1.000+ impressões)', rows.filter(item => matchesContext(item, 'lowCtrAds')).length, 'Somente impressões e cliques patrocinados completos no XLSX; não mede visitas orgânicas.']] : []),
        ['TACOS fora da meta', rows.filter(item => matchesContext(item, 'highTacos')).length, 'Itens com TACOS acima da meta de 3%.'],
        ['Dependencia de Ads > 50%', rows.filter(item => matchesContext(item, 'adsDependency')).length, 'Mais de 50% da receita direta veio de ADS.'],
        ['Preco acima da media > 5%', rows.filter(item => matchesContext(item, 'priceAboveAvg')).length, 'Preco atual acima da media vendida em mais de 5%; revisar elasticidade e impacto em conversao.'],
        ['Requer atencao', rows.filter(item => matchesContext(item, 'attention')).length, 'Itens com alerta relevante ou acao de revisao.'],
        ['Oportunidade para anunciar', rows.filter(item => matchesContext(item, 'opportunity')).length, 'Venda no periodo sem investimento ADS.']
      ];
      document.getElementById('alerts').innerHTML = `<table>
        <tr><th>Filtro de analise</th><th class="num">Qtd.</th><th>Leitura</th></tr>
        ${{stats.map(stat => `<tr><td>${{safe(stat[0])}}</td><td class="num">${{stat[1] === null ? 'N/D' : num(stat[1])}}</td><td>${{safe(stat[2])}}</td></tr>`).join('')}}
      </table>`;
    }}
    function detailKey(item) {{
      return [currentViewMode, item.detailScope || '', item.detailId || '', item.campaignKey || item.campaign || '', item.sku || '', item.code || ''].join('|');
    }}
    function listBlock(title, rows) {{
      const values = (rows || []).filter(Boolean);
      return `<div class="detail-block"><h3>${{safe(title)}}</h3>${{values.length ? `<ul>${{values.map(value => `<li>${{safe(value)}}</li>`).join('')}}</ul>` : '<div class="muted">Sem informacao adicional.</div>'}}</div>`;
    }}
    function campaignChildren(item) {{
      const sourceChildren = item.children || [];
      if (!sourceChildren.length) return '';
      const title = item.detailScope === 'family' ? 'Condições da família' : item.detailScope === 'mlbu' ? 'Condições da variação/MLBU' : 'Itens da campanha';
      const children = campaignChildrenForDisplay(sourceChildren);
      const countText = children.length === sourceChildren.length ? `${{num(children.length)}} item(ns)` : `${{num(children.length)}} de ${{num(sourceChildren.length)}} item(ns)`;
      return `<div class="detail-block campaign-child-block" style="grid-column:1/-1"><h3>${{safe(title)}}</h3><div class="campaign-child-tools"><input type="search" data-campaign-child-search value="${{safe(campaignChildQuery)}}" placeholder="Pesquisar SKU, anúncio, título, condição ou alerta"><span class="campaign-child-count">${{countText}}</span></div><div class="campaign-child-scroll" tabindex="0" aria-label="Tabela de itens da campanha; role horizontal e verticalmente"><table class="child-table">
        <thead><tr><th>${{campaignChildSortable('SKU', 'sku')}}</th><th>${{campaignChildSortable('Anúncio', 'code')}}</th><th>${{campaignChildSortable('Condição/opção', 'condition')}}</th><th>${{campaignChildSortable('Título', 'title')}}</th><th class="num">${{campaignChildSortable('Pedidos', 'orders')}}</th><th class="num">${{campaignChildSortable('Unidades', 'units')}}</th><th class="num">${{campaignChildSortable('Receita', 'revenue')}}</th><th class="num">${{campaignChildSortable('Receita ADS', 'adsRevenue')}}</th><th class="num">${{campaignChildSortable('Invest.', 'investment')}}</th><th class="num">${{campaignChildSortable('CTR', 'ctr')}}</th><th class="num">${{campaignChildSortable('CVR', 'cvr')}}</th><th class="num">${{campaignChildSortable('TACOS', 'tacos')}}</th><th>${{campaignChildSortable('Alerta', 'alert')}}</th></tr></thead>
        <tbody>${{children.map(child => `<tr><td data-label="SKU">${{safe(child.sku || '(sem SKU)')}}<div class="muted">${{safe(skuScopeNote(child))}}</div></td><td data-label="Anúncio">${{safe(child.code || '')}}</td><td data-label="Condição/opção">${{safe(child.conditionLabel || 'Sem vinculo MLBU')}}<div class="muted">${{safe(child.catalogLabel || '')}}</div></td><td data-label="Título">${{safe(child.title || '')}}</td><td class="num" data-label="Pedidos">${{num(child.orders || 0)}}</td><td class="num" data-label="Unidades">${{num(child.units || 0)}}</td><td class="num" data-label="Receita">${{revenueText(child)}}</td><td class="num" data-label="Receita ADS">${{brl(child.adsRevenue || 0)}}</td><td class="num" data-label="Invest.">${{brl(child.investment || 0)}}</td><td class="num" data-label="CTR">${{ctrText(child)}}</td><td class="num" data-label="CVR">${{cvrText(child)}}</td><td class="num" data-label="TACOS">${{tacosText(child)}}</td><td data-label="Alerta">${{safe(child.alertText || 'Sem alerta')}}</td></tr>`).join('')}}</tbody>
      </table></div></div>`;
    }}
    const campaignChildSortKeys = {{
      sku: child => child.sku || '', code: child => child.code || '',
      condition: child => `${{child.conditionLabel || ''}} ${{child.catalogLabel || ''}}`,
      title: child => child.title || '', orders: child => Number(child.orders || 0),
      units: child => Number(child.units || 0), revenue: child => Number(child.totalRevenue || 0),
      adsRevenue: child => Number(child.adsRevenue || 0), investment: child => Number(child.investment || 0),
      ctr: child => Number(child.ctr || 0), cvr: child => Number(child.cvr || 0),
      tacos: child => Number(child.tacos || 0), alert: child => child.alertText || ''
    }};
    function campaignChildSortable(label, key) {{
      const indicator = campaignChildSort.key === key ? (campaignChildSort.direction === 'desc' ? ' ▼' : ' ▲') : ' ↕';
      return `<button class="sortbtn" type="button" data-campaign-child-sort="${{key}}">${{label}}${{indicator}}</button>`;
    }}
    function campaignChildrenForDisplay(children) {{
      const query = campaignChildQuery.trim().toLocaleLowerCase('pt-BR');
      const filtered = children.filter(child => !query || [child.sku, child.code, child.conditionLabel, child.catalogLabel, child.title, child.alertText].filter(Boolean).join(' ').toLocaleLowerCase('pt-BR').includes(query));
      const getter = campaignChildSortKeys[campaignChildSort.key];
      if (!getter) return filtered;
      return [...filtered].sort((a, b) => {{
        const av = getter(a); const bv = getter(b);
        if (typeof av === 'number' || typeof bv === 'number') return campaignChildSort.direction === 'desc' ? bv - av : av - bv;
        const comparison = String(av).localeCompare(String(bv), 'pt-BR', {{ sensitivity:'base' }});
        return campaignChildSort.direction === 'desc' ? -comparison : comparison;
      }});
    }}
    function listingTypeLabel(value) {{
      const labels = {{ gold_pro:'Premium', gold_premium:'Premium', gold_special:'Classico', gold:'Classico' }};
      return labels[String(value || '').toLowerCase()] || (value ? String(value) : 'Nao informado pelo cache');
    }}
    function logisticLabel(value) {{
      const labels = {{ fulfillment:'Full', cross_docking:'Coleta', xd_drop_off:'Agencia/coleta', drop_off:'Agencia' }};
      return labels[String(value || '').toLowerCase()] || (value ? String(value) : 'Nao informado pelo cache');
    }}
    function dailySeriesFor(item) {{
      const rawSources = (item.children && item.children.length) ? item.children : [item];
      const sourcesByCode = new Map();
      rawSources.forEach((source, index) => {{
        const code = String(source.code || '').trim();
        const key = code ? `code:${{code}}` : `row:${{index}}`;
        if (!sourcesByCode.has(key)) sourcesByCode.set(key, source);
      }});
      const sources = [...sourcesByCode.values()];
      const byDate = new Map();
      sources.forEach(source => (source.dailySeries || []).forEach(row => {{
        const date = String(row.date || '');
        if (!date) return;
        const current = byDate.get(date) || {{date, orders:0, units:0, revenue:0, adsRevenue:0, adsDirectRevenue:0, adsIndirectRevenue:0, investment:0, tacosBaseRevenue:0, impressions:0, clicks:0, adsUnits:0, visits:0, priceFallback:0}};
        current.orders += Number(row.orders || 0);
        current.partial = Boolean(current.partial || row.partial);
        current.salesPresent = Boolean(current.salesPresent || row.salesPresent);
        current.adsPresent = Boolean(current.adsPresent || row.adsPresent);
        current.units += Number(row.units || 0);
        current.revenue += Number(row.revenue || 0);
        current.adsRevenue += Number(row.adsRevenue || 0);
        current.adsDirectRevenue += Number(row.adsDirectRevenue || 0);
        current.adsIndirectRevenue += Number(row.adsIndirectRevenue || 0);
        current.investment += Number(row.investment || 0);
        current.tacosBaseRevenue += Number(row.tacosBaseRevenue || row.revenue || 0);
        current.impressions += Number(row.impressions || 0);
        current.clicks += Number(row.clicks || 0);
        current.adsUnits += Number(row.adsUnits || 0);
        current.visits += Number(row.visits || 0);
        if (Number(row.lastSalePrice || 0) > 0) current.priceFallback = Number(row.lastSalePrice);
        byDate.set(date, current);
      }}));
      const rows = [...byDate.values()]
        .map(row => ({{
          ...row,
          price:row.units > 0 ? row.revenue / row.units : row.priceFallback,
          roas:row.investment > 0 ? row.adsRevenue / row.investment : 0,
          tacos:row.tacosBaseRevenue > 0 ? row.investment / row.tacosBaseRevenue : 0,
        }}))
        .sort((a,b) => a.date.localeCompare(b.date));
      if (!rows.length) return rows;
      const period = DATA.meta?.onlineMode?.onlinePeriod || DATA.meta?.period || DATA.onlineBeta?.requestedPeriod || {{}};
      const dateFrom = String(period.dateFrom || period.date_from || '');
      const dateTo = String(period.dateTo || period.date_to || '');
      if (!/^\\d{{4}}-\\d{{2}}-\\d{{2}}$/.test(dateFrom) || !/^\\d{{4}}-\\d{{2}}-\\d{{2}}$/.test(dateTo)) return rows;
      const indexed = new Map(rows.map(row => [row.date, row]));
      const complete = [];
      const cursor = new Date(`${{dateFrom}}T12:00:00`);
      const end = new Date(`${{dateTo}}T12:00:00`);
      while (cursor <= end) {{
        const date = cursor.toISOString().slice(0, 10);
        complete.push(indexed.get(date) || {{date, orders:0, units:0, revenue:0, adsRevenue:0, adsDirectRevenue:0, adsIndirectRevenue:0, investment:0, tacosBaseRevenue:0, impressions:0, clicks:0, adsUnits:0, visits:0, roas:0, tacos:0, price:0, priceFallback:0, partial:true, salesPresent:false, adsPresent:false}});
        cursor.setDate(cursor.getDate() + 1);
      }}
      return complete;
    }}
    function chartDateLabel(value) {{
      const parsed = new Date(`${{value}}T12:00:00`);
      if (Number.isNaN(parsed.getTime())) return value;
      return new Intl.DateTimeFormat('pt-BR', {{day:'numeric', month:'short'}}).format(parsed).replace(/\\s+de\\s+/g, ' ');
    }}
    function observedDailyRevenueFor(item) {{
      const rawSources = (item.children && item.children.length) ? item.children : [item];
      const sourcesByCode = new Map();
      rawSources.forEach((source, index) => {{
        const code = String(source.code || '').trim();
        const key = code ? `code:${{code}}` : `row:${{index}}`;
        if (!sourcesByCode.has(key)) sourcesByCode.set(key, source);
      }});
      const byDate = new Map();
      [...sourcesByCode.values()].forEach(source => (source.dailySeries || []).forEach(row => {{
        const date = String(row.date || '');
        if (!/^\\d{{4}}-\\d{{2}}-\\d{{2}}$/.test(date)) return;
        const current = byDate.get(date) || {{revenue:0, units:0, orders:0, visits:0}};
        current.revenue += Number(row.revenue || 0);
        current.units += Number(row.units || 0);
        current.orders += Number(row.orders || 0);
        current.visits += Number(row.visits || 0);
        byDate.set(date, current);
      }}));
      return [...byDate.entries()].map(([date, values]) => ({{date, ...values}})).sort((a, b) => a.date.localeCompare(b.date));
    }}
    function salesTrendInline(item) {{
      return performance7dInline(item);
    }}
    function chartLongDate(value) {{
      const parsed = new Date(`${{value}}T12:00:00`);
      if (Number.isNaN(parsed.getTime())) return value;
      return new Intl.DateTimeFormat('pt-BR', {{weekday:'short', day:'2-digit', month:'short', year:'numeric'}}).format(parsed);
    }}
    function chartMetricConfig(metric) {{
      const configs = {{
        revenue:{{label:'Faturamento bruto', color:'#7f56d9', format:brl}},
        adsRevenue:{{label:'Receita atribuida Ads', color:'#175cd3', format:brl}},
        investment:{{label:'Investimento Ads', color:'#d92d20', format:brl}},
        roas:{{label:'ROAS realizado', color:'#039855', format:value => `${{Number(value || 0).toLocaleString('pt-BR', {{minimumFractionDigits:2, maximumFractionDigits:2}})}}x`}},
        tacos:{{label:'TACOS realizado', color:'#dc6803', format:value => pct(Number(value || 0))}},
        units:{{label:'Unidades vendidas', color:'#1570ef', format:value => num(value)}},
        orders:{{label:'Pedidos', color:'#12b76a', format:value => num(value)}},
        price:{{label:'Preco medio vendido', color:'#f79009', format:brl}},
        visits:{{label:'Visitas dos produtos', color:'#087f5b', format:num}},
        cancelledOrders:{{label:'Vendas canceladas', color:'#c92a2a', format:num}},
      }};
      return configs[metric] || configs.revenue;
    }}
    function campaignConfigFor(item) {{
      const sources = (item.children && item.children.length) ? item.children : [item];
      const configs = new Map();
      sources.forEach(source => {{
        const id = String(source.campaignId || '');
        const budget = source.campaignBudget == null ? null : Number(source.campaignBudget);
        const target = source.campaignTargetRoas == null ? null : Number(source.campaignTargetRoas);
        if (!id || (budget == null && target == null)) return;
        configs.set(`${{id}}|${{budget}}|${{target}}`, {{id, budget, target}});
      }});
      const values = [...configs.values()];
      if (!values.length) return {{count:0, budget:null, target:null}};
      if (values.length > 1) return {{count:values.length, budget:null, target:null}};
      return {{count:1, ...values[0]}};
    }}
    function campaignConfigInline(item) {{
      const config = campaignConfigFor(item);
      if (config.count > 1) return `<div class="campaign-config-inline">${{config.count}} configuracoes de campanha</div>`;
      if (!config.count) return '';
      const parts = [];
      if (config.target != null) parts.push(`Meta ${{config.target.toLocaleString('pt-BR', {{maximumFractionDigits:2}})}}x`);
      if (config.budget != null) parts.push(`Orcamento medio diario ${{brl(config.budget)}}`);
      return parts.length ? `<div class="campaign-config-inline">${{safe(parts.join(' · '))}}</div>` : '';
    }}
    function smoothChartPath(points) {{
      if (!points.length) return '';
      if (points.length === 1) return `M ${{points[0][0]}} ${{points[0][1]}}`;
      let path = `M ${{points[0][0]}} ${{points[0][1]}}`;
      for (let index = 0; index < points.length - 1; index += 1) {{
        const p0 = points[Math.max(0, index - 1)];
        const p1 = points[index];
        const p2 = points[index + 1];
        const p3 = points[Math.min(points.length - 1, index + 2)];
        const c1x = p1[0] + (p2[0] - p0[0]) / 6;
        const c1y = p1[1] + (p2[1] - p0[1]) / 6;
        const c2x = p2[0] - (p3[0] - p1[0]) / 6;
        const c2y = p2[1] - (p3[1] - p1[1]) / 6;
        path += ` C ${{c1x.toFixed(1)}} ${{c1y.toFixed(1)}}, ${{c2x.toFixed(1)}} ${{c2y.toFixed(1)}}, ${{p2[0].toFixed(1)}} ${{p2[1].toFixed(1)}}`;
      }}
      return path;
    }}
    function movingAverage(values) {{
      return values.map((value, index) => {{
        const start = Math.max(0, index - 1);
        const end = Math.min(values.length - 1, index + 1);
        const slice = values.slice(start, end + 1);
        return slice.reduce((total, current) => total + current, 0) / slice.length;
      }});
    }}
    function chartScale(values, metric) {{
      if (metric === 'tacos') return {{min:0, max:.15}};
      const finite = values.filter(value => Number.isFinite(value));
      if (!finite.length) return {{min:0, max:1}};
      const rawMin = Math.min(...finite);
      const rawMax = Math.max(...finite);
      if (metric !== 'price') return {{min:0, max:Math.max(1, rawMax * 1.12)}};
      if (rawMax === rawMin) {{
        const padding = Math.max(1, rawMax * .06);
        return {{min:Math.max(0, rawMin - padding), max:rawMax + padding}};
      }}
      const padding = (rawMax - rawMin) * .18;
      return {{min:Math.max(0, rawMin - padding), max:rawMax + padding}};
    }}
    function chartMetricAvailable(row, metric) {{
      if (['visits','cancelledOrders'].includes(metric)) return typeof row[metric] === 'number' && Number.isFinite(row[metric]);
      if (!row.partial) return true;
      if (['adsRevenue', 'investment', 'roas'].includes(metric)) return Boolean(row.adsPresent);
      if (metric === 'tacos') return Boolean(row.adsPresent && row.salesPresent);
      return Boolean(row.salesPresent);
    }}
    function renderDailyMetric(root, metric) {{
      const sourceRows = JSON.parse(decodeURIComponent(root.dataset.chartSeries || '%5B%5D'));
      const rows = sourceRows;
      const independentMetric = ['visits','cancelledOrders'].includes(metric);
      const hasPartial = independentMetric ? rows.some(row => !chartMetricAvailable(row, metric)) : rows.some(row => row.partial);
      const config = chartMetricConfig(metric);
      const comparisonRoot = root.querySelector('.period-chart-comparison');
      if (comparisonRoot) comparisonRoot.innerHTML = periodComparisonInline(metric);
      if (comparisonRoot && ['visits','cancelledOrders'].includes(metric) && (DATA.periodSummary || {{}})[metric] == null) {{
        root.querySelector('.chart-summary').textContent = config.label + ': N/D — fonte ou cobertura do período indisponível.';
        root.querySelector('.chart-canvas').innerHTML = '<div class="muted" style="padding:28px">Nenhum zero foi inferido. Cancelamentos não são devoluções; visitas de 7 dias não substituem o período selecionado.</div>';
        root.querySelectorAll('[data-chart-metric]').forEach(button => button.classList.toggle('active', button.dataset.chartMetric === metric));
        return;
      }}
      const values = rows.map(row => Number(row[metric] || 0));
      const totals = rows.reduce((sum, row) => ({{
        adsRevenue:sum.adsRevenue + Number(row.adsRevenue || 0),
        investment:sum.investment + Number(row.investment || 0),
        tacosBaseRevenue:sum.tacosBaseRevenue + Number(row.tacosBaseRevenue || 0),
      }}), {{adsRevenue:0, investment:0, tacosBaseRevenue:0}});
      const arithmeticAverage = values.reduce((total, value) => total + value, 0) / Math.max(values.length, 1);
      const average = metric === 'roas'
        ? (totals.investment > 0 ? totals.adsRevenue / totals.investment : 0)
        : metric === 'tacos'
          ? (totals.tacosBaseRevenue > 0 ? totals.investment / totals.tacosBaseRevenue : 0)
          : arithmeticAverage;
      const reference = metric === 'roas'
        ? Number(root.dataset.targetRoas || 0)
        : metric === 'investment'
          ? Number(root.dataset.campaignBudget || 0)
          : 0;
      const canvas = root.querySelector('.chart-canvas');
      root.dataset.activeMetric = metric;
      root.querySelectorAll('[data-chart-metric]').forEach(button => button.classList.toggle('active', button.dataset.chartMetric === metric));
      const summaryLabel = ['roas', 'tacos'].includes(metric) ? 'Resultado do periodo' : 'Media do periodo';
      root.querySelector('.chart-summary').textContent = `${{config.label}} por dia. ${{summaryLabel}}: ${{config.format(average)}}.`;
      if (hasPartial) root.querySelector('.chart-summary').textContent = 'Dados parciais / cobertura nao comprovada: valores disponiveis, sujeitos a atualizacao. N/D = sem dados. Media e tendencia omitidas.';
      if (!rows.length || (metric === 'price' && !values.some(value => value > 0))) {{
        canvas.innerHTML = '<div class="muted" style="padding:28px">O snapshot ainda nao possui preco diario suficiente para esta visualizacao.</div>';
        return;
      }}
      const width = 1040, height = metric === 'tacos' ? 360 : 300, left = 76, right = 28, top = 48, bottom = 52;
      const chartW = width - left - right, chartH = height - top - bottom;
      const scale = chartScale(reference > 0 ? [...values, reference] : values, metric);
      const range = Math.max(.0001, scale.max - scale.min);
      const step = chartW / Math.max(rows.length, 1);
      const x = index => left + step * index + step / 2;
      const plottedValue = value => metric === 'tacos'
        ? Math.min(scale.max, Math.max(scale.min, Number(value)))
        : Number(value);
      const y = value => top + chartH - ((plottedValue(value) - scale.min) / range * chartH);
      const ticks = metric === 'tacos'
        ? Array.from({{length:16}}, (_, index) => index / 100)
        : Array.from({{length:5}}, (_, index) => scale.min + ((scale.max - scale.min) * index / 4));
      const grid = ticks.map(value => `<g><line class="chart-grid" x1="${{left}}" y1="${{y(value).toFixed(1)}}" x2="${{width-right}}" y2="${{y(value).toFixed(1)}}"/><text class="chart-axis" x="${{left-12}}" y="${{(y(value)+4).toFixed(1)}}" text-anchor="end">${{safe(config.format(value))}}</text></g>`).join('');
      const averageY = y(average).toFixed(1);
      const averageLine = `<line class="chart-average-line" x1="${{left}}" y1="${{averageY}}" x2="${{width-right}}" y2="${{averageY}}"/><text class="chart-average-label" x="${{width-right-4}}" y="22" text-anchor="end">${{safe(summaryLabel)}} ${{safe(config.format(average))}}</text>`;
      const referenceY = reference > 0 ? y(reference).toFixed(1) : '';
      const referenceLabel = metric === 'roas' ? 'Meta ROAS' : 'Orcamento medio diario';
      const referenceLine = reference > 0
        ? `<line class="chart-reference-line" x1="${{left}}" y1="${{referenceY}}" x2="${{width-right}}" y2="${{referenceY}}"/><text class="chart-reference-label" x="${{left+4}}" y="22">${{safe(referenceLabel)}} ${{safe(config.format(reference))}}</text>`
        : '';
      const labelEvery = Math.max(1, Math.ceil(rows.length / 9));
      const xLabels = rows.map((row,index) => (index % labelEvery === 0 || index === rows.length - 1) ? `<text class="chart-axis" x="${{x(index).toFixed(1)}}" y="${{height-18}}" text-anchor="middle">${{safe(chartDateLabel(row.date))}}</text>` : '').join('');
      const barWidth = Math.max(8, Math.min(34, step * .62));
      const lineOnly = ['price', 'roas', 'tacos'].includes(metric);
      const bars = lineOnly ? '' : rows.map((row,index) => {{
        if (!chartMetricAvailable(row, metric)) return '';
        const barY = y(values[index]);
        return `<rect class="chart-bar" x="${{(x(index)-barWidth/2).toFixed(1)}}" y="${{barY.toFixed(1)}}" width="${{barWidth.toFixed(1)}}" height="${{Math.max(0, top+chartH-barY).toFixed(1)}}" rx="${{Math.min(7,barWidth/3).toFixed(1)}}" fill="${{config.color}}" fill-opacity=".46"/>`;
      }}).join('');
      const trendValues = lineOnly ? values : movingAverage(values);
      const points = trendValues.map((value,index) => [x(index), y(value)]);
      const path = hasPartial ? '' : smoothChartPath(points);
      const area = lineOnly && path ? `${{path}} L ${{x(rows.length-1).toFixed(1)}} ${{(top+chartH).toFixed(1)}} L ${{x(0).toFixed(1)}} ${{(top+chartH).toFixed(1)}} Z` : '';
      const dots = lineOnly ? points.map((point,index) => chartMetricAvailable(rows[index], metric) ? `<circle cx="${{point[0].toFixed(1)}}" cy="${{point[1].toFixed(1)}}" r="4" fill="#fff" stroke="${{rows[index].partial ? '#b45309' : config.color}}" stroke-width="2"/>` : '').join('') : '';
      const partialMarks = rows.map((row,index) => hasPartial && row.partial ? `<text x="${{x(index)}}" y="${{top+12}}" text-anchor="middle" fill="#92400e" font-size="12">${{chartMetricAvailable(row, metric) ? '*' : 'N/D'}}</text>` : '').join('');
      const extremes = metric === 'tacos' ? rows.map((row,index) => {{
        const actual = Number(row.tacos || 0);
        if (actual <= scale.max) return '';
        const pointX = x(index).toFixed(1);
        return `<g><path class="chart-extreme-marker" d="M ${{pointX}} ${{top-2}} l -6 -9 h 12 Z"/><text class="chart-extreme-label" x="${{pointX}}" y="${{top-16}}" text-anchor="middle">${{safe(config.format(actual))}}</text></g>`;
      }}).join('') : '';
      const hitWidth = Math.max(12, step);
      const hits = rows.map((row,index) => `<g><rect class="chart-hit" data-chart-index="${{index}}" x="${{(x(index)-hitWidth/2).toFixed(1)}}" y="${{top}}" width="${{hitWidth.toFixed(1)}}" height="${{chartH}}"/><line class="chart-hover-line" x1="${{x(index).toFixed(1)}}" y1="${{top}}" x2="${{x(index).toFixed(1)}}" y2="${{top+chartH}}"/></g>`).join('');
      canvas.innerHTML = `<svg class="daily-chart" viewBox="0 0 ${{width}} ${{height}}" role="img" aria-label="${{safe(config.label)}} por dia">
        ${{grid}}${{hasPartial ? '' : averageLine}}${{referenceLine}}${{area ? `<path d="${{area}}" fill="${{config.color}}" fill-opacity=".10"/>` : ''}}${{bars}}<path d="${{path}}" fill="none" stroke="${{config.color}}" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round"/>${{dots}}${{extremes}}${{partialMarks}}${{hits}}${{xLabels}}
      </svg>`;
      const tooltip = root.querySelector('.chart-tooltip');
      root.querySelectorAll('[data-chart-index]').forEach(hit => {{
        hit.addEventListener('pointerenter', () => showDailyTooltip(root, tooltip, rows[Number(hit.dataset.chartIndex)], metric, hit));
        hit.addEventListener('pointermove', () => showDailyTooltip(root, tooltip, rows[Number(hit.dataset.chartIndex)], metric, hit));
        hit.addEventListener('pointerleave', () => tooltip.classList.remove('visible'));
      }});
    }}
    function showDailyTooltip(root, tooltip, row, metric, hit) {{
      const stage = root.querySelector('.chart-stage');
      const stageRect = stage.getBoundingClientRect();
      const hitRect = hit.getBoundingClientRect();
      const priceText = Number(row.price || 0) > 0 ? brl(Number(row.price)) : 'Sem venda';
      tooltip.innerHTML = `<b>${{safe(chartLongDate(row.date))}}</b>
        <div class="chart-tooltip-row ${{metric === 'revenue' ? 'active' : ''}}"><span>Faturamento</span><span>${{safe(brl(Number(row.revenue || 0)))}}</span></div>
        <div class="chart-tooltip-row ${{metric === 'adsRevenue' ? 'active' : ''}}"><span>Receita Ads</span><span>${{safe(brl(Number(row.adsRevenue || 0)))}}</span></div>
        <div class="chart-tooltip-row ${{metric === 'investment' ? 'active' : ''}}"><span>Investimento Ads</span><span>${{safe(brl(Number(row.investment || 0)))}}</span></div>
        <div class="chart-tooltip-row ${{metric === 'roas' ? 'active' : ''}}"><span>ROAS realizado</span><span>${{safe(chartMetricConfig('roas').format(Number(row.roas || 0)))}}</span></div>
        <div class="chart-tooltip-row ${{metric === 'tacos' ? 'active' : ''}}"><span>TACOS realizado</span><span>${{safe(chartMetricConfig('tacos').format(Number(row.tacos || 0)))}}</span></div>
        <div class="chart-tooltip-row ${{metric === 'units' ? 'active' : ''}}"><span>Unidades</span><span>${{num(Number(row.units || 0))}}</span></div>
        <div class="chart-tooltip-row ${{metric === 'orders' ? 'active' : ''}}"><span>Pedidos</span><span>${{num(Number(row.orders || 0))}}</span></div>
        <div class="chart-tooltip-row ${{metric === 'price' ? 'active' : ''}}"><span>Preco medio</span><span>${{safe(priceText)}}</span></div>`;
      const relativeX = hitRect.left - stageRect.left + hitRect.width / 2;
      if (row.partial) {{
        tooltip.insertAdjacentHTML('afterbegin', '<div style="color:#92400e;font-weight:700">* Parcial — cobertura nao comprovada</div>');
        const metrics = ['revenue','adsRevenue','investment','roas','tacos','units','orders','price'];
        tooltip.querySelectorAll('.chart-tooltip-row').forEach((entry,index) => {{
          if (!chartMetricAvailable(row, metrics[index])) entry.lastElementChild.textContent = 'N/D — sem dados';
        }});
      }}
      if (['visits','cancelledOrders'].includes(metric)) {{
        const value = chartMetricAvailable(row, metric) ? num(row[metric]) : 'N/D — sem dados';
        tooltip.insertAdjacentHTML('beforeend', `<div class="chart-tooltip-row active"><span>${{safe(chartMetricConfig(metric).label)}}</span><span>${{safe(value)}}</span></div>`);
      }}
      tooltip.classList.add('visible');
      const halfWidth = tooltip.getBoundingClientRect().width / 2;
      tooltip.style.left = `${{Math.max(halfWidth + 8, Math.min(stageRect.width - halfWidth - 8, relativeX))}}px`;
      tooltip.style.top = '10px';
    }}
    function activateDailyCharts() {{
      document.querySelectorAll('[data-daily-chart]').forEach(root => {{
        const key = root.dataset.chartKey || '';
        const metric = dailyChartMetric.get(key) || 'revenue';
        if (root.dataset.chartReady === '1') {{
          renderDailyMetric(root, metric);
          return;
        }}
        root.querySelectorAll('[data-chart-metric]').forEach(button => button.addEventListener('click', () => {{
          dailyChartMetric.set(key, button.dataset.chartMetric);
          renderDailyMetric(root, button.dataset.chartMetric);
        }}));
        root.dataset.chartReady = '1';
        renderDailyMetric(root, metric);
      }});
    }}
    function activateAccountDailyChart() {{
      const root = document.querySelector('[data-account-daily-chart]');
      if (!root) return;
      const sourceRows = Array.isArray(DATA.accountDailySeries) ? DATA.accountDailySeries : [];
      if (!sourceRows.length) {{
        root.querySelector('.chart-summary').textContent = 'A série diária da conta ainda não está disponível';
        root.querySelector('.chart-canvas').innerHTML = '<div class="muted" style="padding:28px">Os snapshots diarios ainda nao entregaram dados para esta conta e periodo. Nenhum zero foi inventado.</div>';
        root.querySelectorAll('[data-chart-metric]').forEach(button => button.disabled = true);
        return;
      }}
      root.dataset.chartSeries = encodeURIComponent(JSON.stringify(sourceRows));
      root.dataset.targetRoas = '';
      root.dataset.campaignBudget = '';
      activateDailyCharts();
    }}
    function itemDailyLeaves(item) {{
      const leaves = [];
      (function visit(source) {{
        if (source.children && source.children.length) source.children.forEach(visit);
        else leaves.push(source);
      }})(item);
      return leaves;
    }}
    function itemDailyPending(item) {{
      return Boolean(DATA.meta?.itemDailyOnDemand) && itemDailyLeaves(item).some(leaf => leaf.dailySeries === undefined);
    }}
    function loadItemDaily(item) {{
      // Histórico diário por anúncio vem do servidor ao abrir o detalhe (não fica embutido na página).
      const leaves = itemDailyLeaves(item).filter(leaf => leaf.dailySeries === undefined && leaf.code);
      if (!leaves.length || item._dailyLoading) return Promise.resolve();
      item._dailyLoading = true;
      const period = DATA.meta?.onlineMode?.onlinePeriod || DATA.meta?.period || {{}};
      const partial = (DATA.accountDailySeries || []).some(row => row.partial !== false) ? '1' : '0';
      const codes = [...new Set(leaves.map(leaf => String(leaf.code)))];
      const chunks = [];
      for (let start = 0; start < codes.length; start += 50) chunks.push(codes.slice(start, start + 50));
      // Todos os pedaços ou nenhum: soma parcial de um grupo grande nunca é exibida.
      return Promise.all(chunks.map(chunk => {{
        const query = new URLSearchParams({{codes:chunk.join(','), date_from:String(period.dateFrom || period.date_from || ''), date_to:String(period.dateTo || period.date_to || ''), partial}});
        return fetch(`/online/item-daily?${{query}}`, {{credentials:'same-origin', headers:{{Accept:'application/json'}}}})
          .then(response => response.ok ? response.json() : {{ok:false}})
          .catch(() => ({{ok:false}}));
      }})).then(payloads => {{
          item._dailyLoading = false;
          if (payloads.some(payload => !payload || payload.ok !== true)) {{ item._dailyFailed = true; return; }}
          const series = Object.assign({{}}, ...payloads.map(payload => payload.series || {{}}));
          leaves.forEach(leaf => {{ leaf.dailySeries = series[String(leaf.code)] || []; }});
        }});
    }}
    function dailyChartBlock(item) {{
      if (itemDailyPending(item)) {{
        const message = item._dailyFailed
          ? 'A serie diaria deste anuncio nao pode ser carregada agora. Nenhum zero foi inventado.'
          : 'Carregando a serie diaria deste anuncio...';
        return `<div class="detail-block detail-block-wide" data-item-daily-pending><h3>Vendas diarias do periodo</h3><div class="muted">${{message}}</div></div>`;
      }}
      const rows = dailySeriesFor(item);
      if (!rows.length) return `<div class="detail-block detail-block-wide"><h3>Vendas diarias do periodo</h3><div class="muted">A serie diaria ainda nao foi entregue pelo snapshot desta conta. Nenhum zero foi inventado.</div></div>`;
      const key = detailKey(item);
      const encoded = encodeURIComponent(JSON.stringify(rows));
      const campaignConfig = campaignConfigFor(item);
      const configText = value => value == null ? 'Nao informado' : value;
      const budgetText = campaignConfig.count > 1 ? `${{campaignConfig.count}} configuracoes de campanha` : configText(campaignConfig.budget == null ? null : brl(campaignConfig.budget));
      const targetText = campaignConfig.count > 1 ? `${{campaignConfig.count}} configuracoes de campanha` : configText(campaignConfig.target == null ? null : `${{campaignConfig.target.toLocaleString('pt-BR', {{maximumFractionDigits:2}})}}x`);
      const realizedRoas = Number(item.roas || 0).toLocaleString('pt-BR', {{minimumFractionDigits:2, maximumFractionDigits:2}}) + 'x';
      const realizedTacos = pct(Number(item.tacos || 0));
      const targetData = campaignConfig.count === 1 && campaignConfig.target != null ? campaignConfig.target : '';
      const budgetData = campaignConfig.count === 1 && campaignConfig.budget != null ? campaignConfig.budget : '';
      return `<div class="detail-block detail-block-wide daily-chart-card" data-daily-chart data-chart-key="${{safe(key)}}" data-chart-series="${{safe(encoded)}}" data-target-roas="${{safe(targetData)}}" data-campaign-budget="${{safe(budgetData)}}"><div class="campaign-config-grid"><div class="campaign-config-card"><span>Orcamento medio diario</span><b>${{safe(budgetText)}}</b></div><div class="campaign-config-card"><span>ROAS objetivo</span><b>${{safe(targetText)}}</b></div><div class="campaign-config-card"><span>ROAS realizado</span><b>${{safe(realizedRoas)}}</b></div><div class="campaign-config-card"><span>TACOS realizado</span><b>${{safe(realizedTacos)}}</b></div></div><div class="chart-head"><div><h3>Desempenho diario do produto</h3><div class="chart-summary">Selecione uma metrica para visualizar.</div></div><div class="chart-metric-tabs" role="group" aria-label="Metrica do grafico"><button class="chart-metric-button" type="button" data-chart-metric="revenue">Faturamento</button><button class="chart-metric-button" type="button" data-chart-metric="adsRevenue">Receita Ads</button><button class="chart-metric-button" type="button" data-chart-metric="investment">Investimento</button><button class="chart-metric-button" type="button" data-chart-metric="roas">ROAS</button><button class="chart-metric-button" type="button" data-chart-metric="tacos">TACOS</button><button class="chart-metric-button" type="button" data-chart-metric="units">Unidades</button><button class="chart-metric-button" type="button" data-chart-metric="orders">Pedidos</button><button class="chart-metric-button" type="button" data-chart-metric="price">Preco medio</button></div></div><div class="chart-stage"><div class="chart-canvas"></div><div class="chart-tooltip"></div></div></div>`;
    }}
    function shippingBadgeText(item) {{
      const price = Number(item.currentPrice || item.lastPrice || 0);
      if (item.freeShipping === true) {{
        if (price > 0 && price < 79) {{
          if (item.fastShipping === true) return 'Frete gratis e rapido';
          if (item.fastShipping === false) return 'Frete gratis';
          return 'Frete gratis; rapidez nao informada';
        }}
        return price >= 79 ? 'Frete gratis obrigatorio' : 'Frete gratis';
      }}
      if (item.freeShipping === false) return 'Frete por conta do comprador';
      return 'Frete nao informado';
    }}
    function listingBadges(item) {{
      const listing = listingTypeLabel(item.listingTypeId);
      const shipping = shippingBadgeText(item);
      const listingClass = listing === 'Premium' ? 'premium' : listing === 'Classico' ? 'classic' : '';
      const shippingClass = item.freeShipping === true ? 'shipping-on' : item.freeShipping === false ? 'shipping-off' : '';
      return `<div class="listing-badges"><span class="listing-mini-badge ${{listingClass}}">${{safe(listing)}}</span><span class="listing-mini-badge ${{shippingClass}}">${{safe(shipping)}}</span></div>`;
    }}
    function listingFactsBlock(item) {{
      const freeShipping = shippingBadgeText(item);
      const shippingCost = Number(item.shippingCost || 0) > 0 ? brl(item.shippingCost) : 'Nao fornecido pelo cache';
      return `<div class="detail-block detail-block-wide"><h3>Condicao comercial do anuncio</h3><div class="listing-facts">
        <div class="listing-fact"><span class="muted">Classificacao</span><b>${{safe(listingTypeLabel(item.listingTypeId))}}</b></div>
        <div class="listing-fact"><span class="muted">Logistica</span><b>${{safe(logisticLabel(item.logisticType))}}</b></div>
        <div class="listing-fact"><span class="muted">Frete gratis</span><b>${{safe(freeShipping)}}</b></div>
        <div class="listing-fact"><span class="muted">Custo estimado do frete</span><b>${{safe(shippingCost)}}</b></div>
        <div class="listing-fact"><span class="muted">Preco do anuncio no snapshot</span><b>${{item.currentPrice ? brl(item.currentPrice) : 'Nao informado'}}</b></div>
        <div class="listing-fact"><span class="muted">Preco da ultima venda</span><b>${{item.lastSalePrice ? brl(item.lastSalePrice) : 'Nao informado'}}</b></div>
        <div class="listing-fact"><span class="muted">Preco medio vendido</span><b>${{item.avgSalePrice ? brl(item.avgSalePrice) : 'Sem venda no periodo'}}</b></div>
        <div class="listing-fact"><span class="muted">Ultima venda</span><b>${{item.lastSaleDate ? safe(formatLastSaleDate(item.lastSaleDate)) : 'Nao informada'}}</b></div>
      </div></div>`;
    }}
    function aggregateFactsBlock(item) {{
      const scope = item.detailScope === 'family' ? 'Família' : 'Variação/MLBU';
      return `<div class="detail-block detail-block-wide"><h3>Resumo consolidado da ${{safe(scope)}}</h3><div class="listing-facts">
        <div class="listing-fact"><span class="muted">Pedidos</span><b>${{num(item.orders || 0)}}</b></div>
        <div class="listing-fact"><span class="muted">Unidades</span><b>${{num(item.units || 0)}}</b></div>
        <div class="listing-fact"><span class="muted">Receita total</span><b>${{revenueText(item)}}</b></div>
        <div class="listing-fact"><span class="muted">Receita atribuída Ads</span><b>${{brl(item.adsRevenue || 0)}}</b></div>
        <div class="listing-fact"><span class="muted">Investimento Ads</span><b>${{brl(item.investment || 0)}}</b></div>
        <div class="listing-fact"><span class="muted">TACOS consolidado</span><b>${{tacosText(item)}}</b></div>
        <div class="listing-fact"><span class="muted">ROAS consolidado</span><b>${{Number(item.roas || 0).toLocaleString('pt-BR', {{minimumFractionDigits:2, maximumFractionDigits:2}})}}x</b></div>
        <div class="listing-fact"><span class="muted">Última venda do conjunto</span><b>${{item.lastSaleDate ? safe(formatLastSaleDate(item.lastSaleDate)) : 'Não informada'}}</b></div>
      </div></div>`;
    }}
    function promotionDate(offsetDays) {{
      const value = new Date();
      value.setUTCDate(value.getUTCDate() + offsetDays);
      return value.toISOString().slice(0, 10);
    }}
    function promotionDraftPeriod(code, index) {{
      const draft = promotionDateDrafts.get(`${{code}}:${{index}}`) || {{}};
      return {{start_date:draft.start || promotionDate(0), finish_date:draft.finish || promotionDate(13)}};
    }}
    function promotionMoney(value) {{
      const number = Number(value || 0);
      return number > 0 ? brl(number) : 'Nao informado';
    }}
    function promotionLimits(row) {{
      const parts = [];
      if (Number(row.min_discounted_price || 0) > 0) parts.push(`minimo ${{brl(Number(row.min_discounted_price))}}`);
      if (Number(row.max_discounted_price || 0) > 0) parts.push(`maximo ${{brl(Number(row.max_discounted_price))}}`);
      if (Number(row.suggested_discounted_price || 0) > 0) parts.push(`sugestao adicional da API ${{brl(Number(row.suggested_discounted_price))}}`);
      return parts.length ? parts.join(' | ') : 'O Mercado Livre validara o limite na previa.';
    }}
    function promotionEffectivePrice(row, item = null) {{
      const preview = Number(row.preview_price);
      if (Number.isFinite(preview) && preview > 0) return preview;
      const price = Number(row.price);
      if (Number.isFinite(price) && price > 0) return price;
      const suggested = Number(row.suggested_discounted_price);
      if (Number.isFinite(suggested) && suggested > 0) return suggested;
      return Number(item?.suggestedTestPrice || 0);
    }}
    function promotionQuoteMatchesPrice(row, price) {{
      const quotePrice = Number(row.receipt_quote?.price);
      return row.receipt_quote?.available === true && Number.isFinite(quotePrice) && Number.isFinite(price) && Math.abs(quotePrice - price) <= 0.01;
    }}
    function promotionDiscountBreakdown(row) {{
      const original = Number(row.original_price);
      const price = Number(row.price);
      const totalRaw = row.discount_percentage;
      const sellerRaw = row.seller_percentage;
      const meliRaw = row.meli_percentage;
      const boostAmountRaw = row.discount_meli_boost_amount;
      const boostPercentRaw = row.discount_meli_boosted_percentage;
      const totalAmount = Number.isFinite(original) && Number.isFinite(price) && original > 0 && price > 0 && original > price
        ? original - price : null;
      const totalPercent = totalAmount !== null ? (totalAmount / original) * 100 : Number(totalRaw);
      const sellerPercent = Number(sellerRaw);
      const meliPercent = Number(meliRaw);
      const hasSeller = sellerRaw !== null && sellerRaw !== undefined && sellerRaw !== '' && Number.isFinite(sellerPercent) && sellerPercent >= 0;
      const hasMeli = meliRaw !== null && meliRaw !== undefined && meliRaw !== '' && Number.isFinite(meliPercent) && meliPercent >= 0;
      const percent = value => `${{value.toLocaleString('pt-BR', {{minimumFractionDigits:0, maximumFractionDigits:2}})}}%`;
      const amountFromPercent = value => Number.isFinite(original) && original > 0 ? brl(original * value / 100) : 'N/D';
      const total = totalAmount !== null || (totalRaw !== null && totalRaw !== undefined && totalRaw !== '' && Number.isFinite(totalPercent) && totalPercent >= 0)
        ? `${{totalAmount !== null ? brl(totalAmount) + ' | ' : ''}}${{percent(totalPercent)}}`
        : 'N/D';
      const seller = hasSeller ? `${{amountFromPercent(sellerPercent)}} | ${{percent(sellerPercent)}}` : 'N/D';
      const meli = hasMeli ? `${{amountFromPercent(meliPercent)}} | ${{percent(meliPercent)}}` : 'N/D';
      const boostAmount = Number(boostAmountRaw);
      const boostPercent = Number(boostPercentRaw);
      const hasBoostAmount = boostAmountRaw !== null && boostAmountRaw !== undefined && boostAmountRaw !== '' && Number.isFinite(boostAmount) && boostAmount > 0;
      const hasBoostPercent = boostPercentRaw !== null && boostPercentRaw !== undefined && boostPercentRaw !== '' && Number.isFinite(boostPercent) && boostPercent > 0;
      const hasBoost = row.boosted_offer === true || hasBoostAmount || hasBoostPercent;
      const boostParts = [];
      if (hasBoostAmount) boostParts.push(brl(boostAmount));
      if (hasBoostPercent) boostParts.push(percent(boostPercent));
      const boost = hasBoost ? (boostParts.length ? boostParts.join(' | ') : 'Informado pelo Mercado Livre') : 'N/D';
      return `<div class="promotion-discount-breakdown"><div><span>Desconto total</span><b>${{total}}</b></div><div><span>Parte do vendedor</span><b>${{seller}}</b></div><div><span>Parte Mercado Livre</span><b>${{meli}}</b></div><div><span>Rebate nas tarifas ML</span><b>${{boost}}</b></div></div>`;
    }}
    function promotionPreviewHtml(item, state) {{
      if (!state.preview) return '';
      const summary = state.preview.summary || {{}};
      const action = String(summary.action || 'join');
      const period = summary.start_date ? `<div>Periodo: <b>${{safe(summary.start_date)}} a ${{safe(summary.finish_date)}}</b></div>` : '';
      const campaign = summary.promotion_name || summary.promotion_id ? `<div>Promocao: <b>${{safe(summary.promotion_name || summary.promotion_id)}}</b></div>` : '';
      const price = Number(summary.deal_price || 0) > 0 ? `<div>Preço atual: ${{promotionMoney(summary.current_price)}} | preço promocional: <b>${{promotionMoney(summary.deal_price)}}</b> | desconto: ${{Number(summary.discount_percent || 0).toLocaleString('pt-BR', {{maximumFractionDigits:2}})}}%</div>` : '';
      const labels = {{remove:'Confirmar saída da promoção', update:'Confirmar alteração no Mercado Livre', replace:'Confirmar substituição do desconto', create_campaign:'Confirmar criação da campanha', create:'Confirmar criação do desconto', join:'Confirmar participação no Mercado Livre'}};
      const processing = state.confirmation?.status === 'processing';
      return `<div class="promotion-preview"><b>Prévia pronta; nenhuma alteração foi aplicada.</b>
        <div>Operação: <b>${{safe(summary.operation_label || action)}}</b></div>${{price}}${{campaign}}${{period}}
        ${{processing ? `<div class="promotion-processing" role="status"><span class="promotion-spinner" aria-hidden="true"></span><span>Solicitação enviada. Consultando a confirmação no Mercado Livre… tentativa ${{num(state.confirmation.attempt || 1)}}.</span></div>` : `<button class="promotion-confirm" type="button" data-promo-confirm="${{safe(item.code)}}">${{safe(labels[action] || 'Confirmar operação no Mercado Livre')}}</button>`}}
      </div>`;
    }}
    function promotionWriteAccessHtml(data) {{
      const access = data?.promotion_write_access || {{}};
      if (access.allowed === false) {{
        return `<div class="promotion-error"><b>Ações bloqueadas para esta conta.</b><br>${{safe(access.reason || 'A conexão atual não possui autorização de escrita em Ofertas e Promoções. Reconecte a conta no Mercado Livre com a permissão de leitura e escrita.')}}</div>`;
      }}
      if (access.allowed === null || access.status === 'unknown') {{
        return `<div class="muted">A autorização de escrita não pôde ser confirmada preventivamente. Você ainda pode gerar a prévia; antes de aplicar, o Mercado Livre validará a permissão e exibirá o motivo se recusá-la.</div>`;
      }}
      return '<div class="promotion-success">Esta conta possui autorização de escrita em Ofertas e Promoções.</div>';
    }}
    function promotionValueCell(value, originalPrice) {{
      if (value == null || value === '') return '<span class="muted">N/D</span>';
      const numeric = Number(value);
      if (!Number.isFinite(numeric) || numeric < 0) return '<span class="muted">—</span>';
      const percent = `${{numeric.toLocaleString('pt-BR', {{maximumFractionDigits:2}})}}%`;
      const amount = Number.isFinite(originalPrice) && originalPrice > 0 ? brl(originalPrice * numeric / 100) : '';
      return `<b>${{percent}}</b>${{amount ? `<small>${{amount}}</small>` : ''}}`;
    }}
    function promotionTotalCell(row) {{
      const original = Number(row.original_price);
      const price = promotionEffectivePrice(row);
      if (Number.isFinite(original) && Number.isFinite(price) && original > price && price > 0) {{
        const percent = (original - price) / original * 100;
        return `<b>${{percent.toLocaleString('pt-BR', {{maximumFractionDigits:2}})}}%</b><small>${{brl(original - price)}}</small>`;
      }}
      return promotionValueCell(row.discount_percentage, original);
    }}
    function promotionFriendlyType(row) {{
      const type = String(row.promotion_type || '').toUpperCase();
      const labels = {{
        LIGHTNING:'Oferta relâmpago', PRICE_DISCOUNT:'Desconto por porcentagem',
        SELLER_CAMPAIGN:'Campanha do vendedor', MARKETPLACE_CAMPAIGN:'Campanha Mercado Livre',
        DEAL:'Oferta especial', SELLER_COUPON_CAMPAIGN:'Cupom do vendedor'
      }};
      return labels[type] || 'Promoção';
    }}
    function promotionDisplayName(row) {{
      const name = String(row.name || '').trim();
      const type = String(row.promotion_type || '').trim();
      return !name || name.toUpperCase() === type.toUpperCase() ? promotionFriendlyType(row) : name;
    }}
    function promotionDateLabel(value) {{
      const match = String(value || '').match(/^(\\d{{4}})-(\\d{{2}})-(\\d{{2}})/);
      return match ? `${{match[3]}}/${{match[2]}}/${{match[1]}}` : 'Não informado';
    }}
    function promotionPeriod(row) {{
      return `Início: ${{promotionDateLabel(row.start_date)}} · Encerramento: ${{promotionDateLabel(row.finish_date)}}`;
    }}
    function promotionStatusLabel(row) {{
      const status = String(row.status || '').toLowerCase();
      if (status === 'started' || status === 'active') return 'Ativa';
      if (['scheduled','programmed','pending'].includes(status)) return 'Programada';
      if (status === 'candidate') return 'Elegível';
      return status ? 'Disponível' : 'Status não informado';
    }}
    function promotionStatusClass(row) {{
      const status = String(row.status || '').toLowerCase();
      return status === 'started' || status === 'active' ? '' : 'candidate';
    }}
    function promotionSameOpportunity(left, right) {{
      const leftId = String(left?.promotion_id || left?.campaign_id || '');
      const rightId = String(right?.promotion_id || right?.campaign_id || '');
      const leftType = String(left?.promotion_type || '').toUpperCase();
      const rightType = String(right?.promotion_type || '').toUpperCase();
      const leftOffer = String(left?.offer_id || '');
      const rightOffer = String(right?.offer_id || '');
      const leftFallback = `${{leftType}}|${{String(left?.name || '')}}|${{String(left?.start_date || '')}}|${{String(left?.finish_date || '')}}`;
      const rightFallback = `${{rightType}}|${{String(right?.name || '')}}|${{String(right?.start_date || '')}}|${{String(right?.finish_date || '')}}`;
      return (leftId && rightId ? leftId === rightId : leftFallback === rightFallback)
        && (!leftType || !rightType || leftType === rightType)
        && (!leftOffer || !rightOffer || leftOffer === rightOffer);
    }}
    function promotionPayoutScore(row, item) {{
      const price = promotionEffectivePrice(row, item);
      const rebate = Number(row.discount_meli_boost_amount || 0);
      return (Number.isFinite(price) ? price : 0) + (Number.isFinite(rebate) ? rebate : 0);
    }}
    function promotionCategory(row) {{
      const type = String(row.promotion_type || '').toUpperCase();
      if (/COUPON|FOLLOWER|ABANDONED/.test(type)) return 1;
      return ['LIGHTNING','PRICE_DISCOUNT','SELLER_CAMPAIGN','MARKETPLACE_CAMPAIGN','DEAL','DOD','SMART','PRE_NEGOTIATED','UNHEALTHY_STOCK','PRICE_MATCHING','SELLER_DISCOUNT'].includes(type) ? 0 : 2;
    }}
    function promotionPriority(row, item = {{}}) {{
      const now = new Date().toISOString().slice(0, 10);
      const start = String(row.start_date || '').slice(0, 10);
      const end = String(row.finish_date || '').slice(0, 10);
      const status = String(row.status || '').toLowerCase();
      const phase = ['finished','ended','expired'].includes(status) || (end && end < now) ? 2 : start && start > now ? 1 : 0;
      const financial = promotionFinancialResult(row, item);
      const quote = row.receipt_quote || {{}};
      const valid = quote.available === true && quote.receipt_before_cost_tax != null && promotionQuoteMatchesPrice(row, promotionEffectivePrice(row, item));
      const receipt = valid ? Number(quote.receipt_before_cost_tax) : NaN;
      const tier = financial.available ? (financial.margin >= promotionMarginTarget ? 0 : 2) : Number.isFinite(receipt) ? 1 : 3;
      return [promotionCategory(row), phase, tier, -(financial.available ? financial.profit : Number.isFinite(receipt) ? receipt : 0)];
    }}
    function promotionCompare(a, b, itemA = {{}}, itemB = itemA) {{
      const left = promotionPriority(a, itemA), right = promotionPriority(b, itemB);
      for (let i = 0; i < left.length; i++) if (left[i] !== right[i]) return left[i] - right[i];
      return 0;
    }}
    function promotionOrganizeTables(html) {{
      return html.replace(/<tbody>([\s\S]*?)<\/tbody>/g, (_, body) => {{
        const rows = (body.match(/<tr [\s\S]*?<\/tr>/g) || []).map((html, index) => {{
          const key = html.match(/data-promotion-priority="([^"]+)"/);
          return {{html, index, priority:key ? key[1].split(',').map(Number) : [2,0,3,0]}};
        }});
        rows.sort((a,b) => {{
          for (let i=0;i<4;i++) if(a.priority[i] !== b.priority[i]) return a.priority[i]-b.priority[i];
          return a.index-b.index;
        }});
        let category = -1;
        const grayLeaders = new Set();
        return '<tbody>' + rows.map(entry => {{
          const next = entry.priority[0];
          const heading = next !== category ? `<tr class="promotion-category-heading"><td colspan="10"><b>${{['Promoções de preço','Cupons e benefícios condicionais','Tipo a confirmar'][next]}}</b><small>${{next === 1 ? 'Condições específicas; não concorrem à melhor promoção de preço.' : 'Disponíveis antes das futuras/encerradas. Sem custos completos: maior recebimento estimado primeiro; não comprova lucro.'}}</small></td></tr>` : '';
          category = next;
          const code = entry.html.match(/data-promotion-item="([^"]+)"/)?.[1];
          const grayLeader = next === 0 && entry.priority[1] === 0 && entry.priority[2] === 1 && code && !grayLeaders.has(code);
          if (grayLeader) grayLeaders.add(code);
          return heading + (grayLeader ? entry.html.replace('<td>', '<td><span style="display:block;background:#eef0f3;color:#526071;padding:4px;border-radius:5px">Maior recebimento disponível — margem não apurada</span>') : entry.html);
        }}).join('') + '</tbody>';
      }});
    }}
    function promotionRankRows(item, rows) {{
      const normalized = rows.map((row, index) => {{
        const allocation = promotionDiscountAllocation(row);
        return {{row, index, total:Number(allocation.total), subsidy:Number(allocation.meli), rebate:Number(row.discount_meli_boost_amount), payout:promotionReceiptValue(row)}};
      }});
      const highestDiscount = Math.max(0, ...normalized.map(entry => Number.isFinite(entry.total) ? entry.total : 0));
      const highestSubsidy = Math.max(0, ...normalized.map(entry => Number.isFinite(entry.subsidy) ? entry.subsidy : 0));
      const highestPayout = Math.max(0, ...normalized.map(entry => Number.isFinite(entry.payout) ? entry.payout : 0));
      return normalized.sort((a, b) =>
        promotionCompare(a.row, b.row, item) || a.index - b.index
      ).map(entry => ({{...entry, bestPayout:entry.payout > 0 && entry.payout === highestPayout, bestDiscount:entry.total > 0 && entry.total === highestDiscount, bestSubsidy:entry.subsidy > 0 && entry.subsidy === highestSubsidy}}));
    }}
    function promotionTotalCellValue(row) {{
      const original = Number(row.original_price);
      const price = promotionEffectivePrice(row);
      if (Number.isFinite(original) && Number.isFinite(price) && original > price && price > 0) return (original - price) / original * 100;
      const percentage = Number(row.discount_percentage);
      return Number.isFinite(percentage) ? percentage : 0;
    }}
    function promotionDiscountAllocation(row) {{
      const total = promotionTotalCellValue(row);
      const sellerRaw = row.seller_percentage;
      const meliRaw = row.meli_percentage;
      let seller = sellerRaw == null || sellerRaw === '' ? null : Number(sellerRaw);
      let meli = meliRaw == null || meliRaw === '' ? null : Number(meliRaw);
      let sellerDerived = false;
      let meliDerived = false;
      let sellerEstimatedFromTotal = false;
      if (!Number.isFinite(seller)) seller = null;
      if (!Number.isFinite(meli)) meli = null;
      if (seller == null && meli != null && Number.isFinite(total)) {{ seller = Math.max(0, total - meli); sellerDerived = true; }}
      if (meli == null && seller != null && Number.isFinite(total)) {{ meli = Math.max(0, total - seller); meliDerived = true; }}
      if (seller == null && meli == null && Number.isFinite(total) && total > 0) {{
        seller = total;
        sellerDerived = true;
        sellerEstimatedFromTotal = true;
      }}
      return {{total, seller, meli, sellerDerived, meliDerived, sellerEstimatedFromTotal}};
    }}
    function promotionAllocationCell(value, original, derived, derivedLabel) {{
      const cell = promotionValueCell(value, original);
      return derived ? `${{cell}}<small>${{safe(derivedLabel || 'Calculado pelo total')}}</small>` : cell;
    }}
    function promotionReceiptValue(row) {{
      if (!promotionQuoteMatchesPrice(row, promotionEffectivePrice(row))) return -Infinity;
      const value = Number(row.receipt_quote?.receipt_before_cost_tax);
      return row.receipt_quote?.available === true && Number.isFinite(value) ? value : -Infinity;
    }}
    function promotionReceiptCell(row) {{
      const quote = row.receipt_quote || {{}};
      if (quote.available !== true) return `<span class="muted">Não calculado</span><small>${{safe(quote.reason || 'Cotação indisponível.')}}</small>`;
      const effectivePrice = promotionEffectivePrice(row);
      if (!promotionQuoteMatchesPrice(row, effectivePrice)) return `<span class="muted">Não calculado</span><small>Cotação recebida para ${{brl(Number(quote.price || 0))}}, diferente do preço da oferta ${{brl(effectivePrice)}}; gere uma prévia antes de aplicar.</small>`;
      const price = Number(quote.price || 0);
      const fee = Number(quote.sale_fee || 0);
      const shipping = Number(quote.shipping_cost || 0);
      const rebate = Number(quote.rebate || 0);
      const receipt = Number(quote.receipt_before_cost_tax || 0);
      return `<b>${{brl(receipt)}}</b><small>${{brl(price)}} − tarifa ${{brl(fee)}} − frete ${{brl(shipping)}}${{rebate > 0 ? ` + rebate ${{brl(rebate)}}` : ''}}</small><small>${{safe(quote.label || 'Antes de custo e imposto')}}</small>`;
    }}
    function promotionDifalValue(price, profile, icmsOutputRate) {{
      if (profile?.difalEnabled !== true || profile?.saleType === 'b2b') return 0;
      const origin = String(profile?.originState || '');
      const destination = String(profile?.destinationState || '');
      const internalRate = Number(profile?.destinationIcmsRate);
      if (!origin || !destination || origin === destination || !Number.isFinite(internalRate)) return 0;
      const interstateRate = Number(icmsOutputRate);
      if (!Number.isFinite(interstateRate)) return 0;
      const interstate = interstateRate / 100;
      const internal = internalRate / 100;
      if (financeDifalDoubleBaseStates.has(destination)) {{
        const firstBase = price - price * interstate;
        const secondBase = firstBase / (1 - internal);
        return Math.max(0, secondBase * internal - price * interstate);
      }}
      return Math.max(0, price * (internal - interstate));
    }}
    function promotionFlexPolicy(price, quote) {{
      const apiWeight = Number(quote?.billable_weight_kg);
      const weightTrusted = quote?.billable_weight_unit === 'kg' && Number.isFinite(apiWeight) && apiWeight > 0;
      const weightEstimated = !weightTrusted;
      const weight = weightEstimated ? 2 : apiWeight;
      const fullBonus = weight <= .5 ? 9.89 : (weight <= 5 ? 10.89 : 14.89);
      const weightBand = weight <= .5 ? 'até 0,5 kg' : (weight <= 5 ? '0,5 a 5 kg' : 'mais de 5 kg');
      let fixedFee = 0;
      let bonus = 0;
      let priceBand = '';
      if (price < 19) {{ fixedFee = 6.25; bonus = fullBonus; priceBand = 'abaixo de R$ 19'; }}
      else if (price < 49) {{ fixedFee = 6.65; bonus = fullBonus; priceBand = 'R$ 19 a R$ 48,99'; }}
      else if (price < 79) {{ fixedFee = 7.75; bonus = fullBonus; priceBand = 'R$ 49 a R$ 78,99'; }}
      else {{
        if (typeof quote?.seller_reputation_green !== 'boolean')
          return {{available:false, reason:'Reputação do vendedor não confirmada pelo Mercado Livre.'}};
        bonus = quote.seller_reputation_green ? fullBonus * .10 : 0;
        priceBand = quote.seller_reputation_green ? 'a partir de R$ 79 com reputação verde' : 'a partir de R$ 79 sem bônus Flex';
      }}
      const apiWeightSource = quote?.billable_weight_source === 'item_package'
        ? 'peso da embalagem do anúncio na API' : 'peso faturável da cotação na API (normalizado para kg)';
      return {{available:true, distance:'média distância', weight, weightBand, weightEstimated,
        weightSource:weightEstimated ? 'faixa intermediária estimada' : apiWeightSource,
        fullBonus, fixedFee, bonus, priceBand}};
    }}
    function financeSkuKey(value) {{
      return String(value || '').normalize('NFKC').trim().replace(/ +/g, ' ').toLocaleUpperCase('pt-BR');
    }}
    function promotionSkuFinance(item) {{
      const sku = String(item?.sku || '').trim();
      const target = financeSkuKey(sku);
      const costMap = financeProfile.costBySku || {{}};
      const fiscalMap = financeProfile.fiscalBySku || {{}};
      const costKey = Object.prototype.hasOwnProperty.call(costMap, sku)
        ? sku : Object.keys(costMap).find(key => financeSkuKey(key) === target);
      const fiscalKey = Object.prototype.hasOwnProperty.call(fiscalMap, sku)
        ? sku : Object.keys(fiscalMap).find(key => financeSkuKey(key) === target);
      const cost = costKey == null ? NaN : Number(costMap[costKey]);
      return {{sku, hasCost:Number.isFinite(cost), cost, profile:fiscalKey == null ? null : fiscalMap[fiscalKey]}};
    }}
    function promotionFinancialResult(row, item) {{
      const quote = row.receipt_quote || {{}};
      const price = Number(quote.price);
      const receipt = Number(quote.receipt_before_cost_tax);
      const fee = Number(quote.sale_fee);
      const freight = Number(quote.shipping_cost);
      const rebate = Number(quote.rebate || 0);
      const skuFinance = promotionSkuFinance(item);
      const cost = skuFinance.cost;
      const profile = skuFinance.profile;
      if (!promotionQuoteMatchesPrice(row, promotionEffectivePrice(row, item)) || ![price,receipt,fee,freight,rebate,cost].every(Number.isFinite) || !profile)
        return {{available:false}};
      const legacyRegime = ['simple','presumed','real'].includes(financeProfile.taxRegime) ? financeProfile.taxRegime : null;
      const regime = ['simple','presumed','real'].includes(profile.taxRegime) ? profile.taxRegime : legacyRegime;
      const flexCarrierCost = Number(profile.flexCarrierCost ?? financeProfile.flexCarrierCost ?? 0);
      if (!regime || !Number.isFinite(flexCarrierCost)) return {{available:false}};
      const flexQuote = row.flex_receipt_quote || {{}};
      const flexActive = Boolean(row.flex_receipt_quote);
      const flexQuoteMatches = flexQuote.available === true && Math.abs(Number(flexQuote.price) - price) <= 0.01;
      const flexPolicyQuote = flexQuoteMatches ? flexQuote : quote;
      const flexPolicy = flexActive && flexCarrierCost > 0
        ? promotionFlexPolicy(price, flexPolicyQuote)
        : {{available:false, reason:flexCarrierCost > 0 ? 'Anúncio sem Flex ativo.' : 'Custo do transportador Flex não informado.'}};
      const flexReady = flexActive && flexCarrierCost > 0 && flexPolicy.available;
      const flexNetCost = flexReady ? flexCarrierCost + flexPolicy.fixedFee - flexPolicy.bonus : NaN;
      const noFlexScenario = {{flexActive, flexAvailable:false, flexCarrierCost, flexPendingReason:flexPolicy.reason || ''}};
      if (regime === 'simple') {{
        const simpleTaxRate = Number(profile.simpleTaxRate ?? financeProfile.profitTaxRate);
        if (!Number.isFinite(simpleTaxRate)) return {{available:false}};
        const rate = simpleTaxRate / 100;
        const tax = price * rate;
        const profit = receipt - cost - tax;
        const flexProfit = flexReady ? profit + freight - flexNetCost : NaN;
        return {{available:true, price, receipt, cost, tax, difal:0, profit, margin:price > 0 ? profit / price * 100 : 0,
          credits:0, debits:tax, fee, freight, rebate, mode:'simple', ...noFlexScenario,
          flexAvailable:flexReady, flexProfit, flexMargin:flexReady && price > 0 ? flexProfit / price * 100 : NaN,
          flexFee:fee, flexFixedFee:flexReady ? flexPolicy.fixedFee : NaN, flexBonus:flexReady ? flexPolicy.bonus : NaN,
          flexWeight:flexReady ? flexPolicy.weight : NaN, flexWeightBand:flexReady ? flexPolicy.weightBand : '',
          flexWeightEstimated:flexReady ? flexPolicy.weightEstimated : false, flexWeightSource:flexReady ? flexPolicy.weightSource : '',
          flexPriceBand:flexReady ? flexPolicy.priceBand : '', flexDistance:flexReady ? flexPolicy.distance : '', flexNetCost,
          flexIgnoredShippingCost:flexReady ? freight : NaN}};
      }}
      const rate = key => {{ const value = Number(profile[key]); return Number.isFinite(value) ? value / 100 : 0; }};
      const grossCost = profile.costBasis !== 'net';
      const real = regime === 'real';
      const inputIpi = grossCost ? cost * rate('ipiInputRate') : 0;
      const inputIcmsProduct = grossCost ? cost * rate('icmsInputRate') : 0;
      const inputPisCost = real && grossCost ? cost * rate('pisCofinsInputRate') : 0;
      const outputIpi = price * rate('ipiOutputRate');
      const outputIcms = price * rate('icmsOutputRate');
      const outputPisBase = Math.max(0, price - outputIpi - outputIcms);
      const outputPis = outputPisBase * rate('pisCofinsOutputRate');
      const presumedTax = regime === 'presumed' ? price * rate('presumedTaxRate') : 0;
      const difal = promotionDifalValue(price, profile, Number(profile.icmsOutputRate));
      const detailedScenario = (scenarioReceipt, scenarioFreight, carrierCost = 0, scenarioFee = fee, scenarioRebate = rebate) => {{
        const commissionFiscalBase = Math.max(0, scenarioFee - scenarioRebate);
        const inputPisCommission = real ? commissionFiscalBase * rate('pisCofinsInputRate') : 0;
        const freightCredit = real && profile.freightCreditEnabled === true;
        const inputPisFreight = freightCredit ? scenarioFreight * rate('pisCofinsInputRate') : 0;
        const inputIcmsFreight = freightCredit ? scenarioFreight * rate('freightIcmsCreditRate') : 0;
        const netIpi = Math.max(0, outputIpi - inputIpi);
        const netIcms = Math.max(0, outputIcms - inputIcmsProduct - inputIcmsFreight);
        const netPis = Math.max(0, outputPis - inputPisCost - inputPisCommission - inputPisFreight);
        const tax = netIpi + netIcms + netPis + presumedTax;
        return {{tax, profit:scenarioReceipt - cost - tax - difal - carrierCost,
          credits:inputIpi + inputIcmsProduct + inputIcmsFreight + inputPisCost + inputPisCommission + inputPisFreight}};
      }};
      const traditional = detailedScenario(receipt, freight);
      const tax = traditional.tax;
      const profit = traditional.profit;
      const flexProfit = flexReady ? profit + freight - flexNetCost : NaN;
      return {{available:true, price, receipt, cost, tax, difal, profit, margin:price > 0 ? profit / price * 100 : 0,
        credits:traditional.credits, debits:outputIpi + outputIcms + outputPis + presumedTax,
        fee, freight, rebate, mode:'detailed', ...noFlexScenario, flexAvailable:flexReady,
        flexProfit, flexMargin:flexReady && price > 0 ? flexProfit / price * 100 : NaN,
        flexFee:fee, flexFixedFee:flexReady ? flexPolicy.fixedFee : NaN, flexBonus:flexReady ? flexPolicy.bonus : NaN,
        flexWeight:flexReady ? flexPolicy.weight : NaN, flexWeightBand:flexReady ? flexPolicy.weightBand : '',
        flexWeightEstimated:flexReady ? flexPolicy.weightEstimated : false, flexWeightSource:flexReady ? flexPolicy.weightSource : '',
        flexPriceBand:flexReady ? flexPolicy.priceBand : '', flexDistance:flexReady ? flexPolicy.distance : '', flexNetCost,
        flexIgnoredShippingCost:flexReady ? freight : NaN}};
    }}
    function promotionMarginCell(row, item) {{
      const quote = row.receipt_quote || {{}};
      const price = Number(quote.price);
      const receipt = Number(quote.receipt_before_cost_tax);
      if (quote.available !== true || !Number.isFinite(price) || price <= 0 || !Number.isFinite(receipt))
        return '<span class="muted">N/D</span>';
      if (!promotionQuoteMatchesPrice(row, promotionEffectivePrice(row, item)))
        return '<span class="muted">N/D</span><small>Cotação divergente; gere uma prévia atualizada.</small>';
      const fee = Number(quote.sale_fee);
      const freight = Number(quote.shipping_cost);
      const rebate = Number(quote.rebate || 0);
      if (![fee, freight, rebate].every(Number.isFinite)) return '<span class="muted">N/D</span>';
      const line = (label, value) => `<div class="promotion-margin-line"><span>${{label}}</span><b>${{value}}</b></div>`;
      const result = promotionFinancialResult(row, item);
      if (result.available) {{
        const margin = result.margin.toLocaleString('pt-BR', {{minimumFractionDigits:2, maximumFractionDigits:2}});
        const flexMargin = result.flexAvailable ? result.flexMargin.toLocaleString('pt-BR', {{minimumFractionDigits:2, maximumFractionDigits:2}}) : '';
        const sku = String(item?.sku || '').trim();
        const skuTarget = Number((typeof financeProfile !== 'undefined' && financeProfile.fiscalBySku || {{}})[sku]?.promotionMinimumMargin);
        const effectiveMarginTarget = Number.isFinite(skuTarget) ? Math.max(promotionMarginTarget, skuTarget) : promotionMarginTarget;
        const flexWarning = result.flexAvailable && result.flexMargin < effectiveMarginTarget;
        const flexScenario = result.flexAvailable ? `<div class="promotion-margin-note"><b>Cenário consultivo Flex · média distância${{result.flexWeightEstimated ? ' · estimado' : ''}}</b>${{line('Tarifa de venda', '−' + brl(result.flexFee))}}${{line('Frete tradicional', 'Desconsiderado')}}${{line(`Taxa Flex · ${{result.flexPriceBand}}`, '−' + brl(result.flexFixedFee))}}${{line(`Bônus ML · ${{result.flexWeightBand}}`, '+' + brl(result.flexBonus))}}${{line('Transportador Flex informado', '−' + brl(result.flexCarrierCost))}}${{line('Custo líquido Flex', '−' + brl(result.flexNetCost))}}${{line('Resultado com Flex', brl(result.flexProfit))}}${{line('Margem com Flex', flexMargin + '%')}}Cálculo validado pela regra da calculadora: substitui o frete normal por transportador + taxa Flex − bônus do Mercado Livre. Peso usado: ${{result.flexWeight.toLocaleString('pt-BR',{{maximumFractionDigits:3}})}} kg (${{safe(result.flexWeightSource)}}).${{result.flexWeightEstimated ? ' Como a API não informou o peso faturável, foi usada a faixa intermediária de 0,5 a 5 kg; o valor é consultivo.' : ''}}</div>` : (result.flexActive ? `<div class="promotion-margin-note"><b>Flex ativo</b> ${{safe(result.flexPendingReason || 'Configure o custo do transportador Flex para calcular o cenário consultivo.')}}</div>` : '');
        const tip = `${{line('Preço promocional', brl(price))}}${{line('Tarifa de venda', '−' + brl(fee))}}${{line('Frete do vendedor', '−' + brl(freight))}}${{rebate > 0 ? line('Rebate ML', '+' + brl(rebate)) : ''}}${{line('Custo do produto', '−' + brl(result.cost))}}${{line('Débitos fiscais', '−' + brl(result.debits))}}${{line('Créditos fiscais aproveitados', '+' + brl(result.credits))}}${{result.difal > 0 ? line('DIFAL', '−' + brl(result.difal)) : line('DIFAL', brl(0))}}<div class="promotion-margin-total">${{line('Lucro líquido estimado', brl(result.profit))}}</div><div class="promotion-margin-note">Margem líquida estimada: ${{margin}}%. Rebate, tarifa e frete vêm da cotação da oportunidade; custo e parâmetros fiscais vêm do SKU. O Flex não compõe esta margem.</div>${{flexScenario}}`;
        const skuFloor = effectiveMarginTarget > promotionMarginTarget ? `<small>Piso do SKU: ${{effectiveMarginTarget.toLocaleString('pt-BR')}}%</small>` : '';
        return `<span class="promotion-margin-value ${{result.margin < effectiveMarginTarget ? 'negative' : 'positive'}}" tabindex="0" aria-label="Margem líquida estimada ${{brl(result.profit)}}, ${{margin}} por cento" data-promotion-margin-tip data-metrics-tip="${{encodeURIComponent(tip)}}">${{brl(result.profit)}}<small>${{margin}}%</small>${{skuFloor}}${{flexWarning ? `<span class="promotion-flex-warning">⚠ Flex ativo: margem ${{flexMargin}}%, abaixo da meta de ${{effectiveMarginTarget.toLocaleString('pt-BR')}}%</span>` : (result.flexActive && !result.flexAvailable ? '<small>Flex ativo · cálculo pendente</small>' : '')}}</span>`;
      }}
      const skuFinance = promotionSkuFinance(item);
      const balanceAfterKnownCost = skuFinance.hasCost ? receipt - skuFinance.cost : receipt;
      const percentage = (balanceAfterKnownCost / price * 100).toLocaleString('pt-BR', {{minimumFractionDigits:2, maximumFractionDigits:2}});
      const costLine = skuFinance.hasCost ? line('Custo do produto', '−' + brl(skuFinance.cost)) : line('Custo do produto', 'Não informado');
      const balanceLabel = skuFinance.hasCost ? 'Saldo após custo · antes de imposto' : 'Saldo antes de custo e imposto';
      const missingLabel = skuFinance.hasCost ? 'Imposto não informado' : 'Custo e imposto não informados';
      const tip = `${{line('Preço promocional', brl(price))}}${{line('Tarifa de venda', '−' + brl(fee))}}${{line('Frete do vendedor', '−' + brl(freight))}}${{rebate > 0 ? line('Rebate ML', '+' + brl(rebate)) : ''}}<div class="promotion-margin-missing">${{costLine}}${{line('Imposto', 'Não informado')}}</div><div class="promotion-margin-total">${{line(balanceLabel, brl(balanceAfterKnownCost))}}</div><div class="promotion-margin-note">MC parcial: ${{percentage}}% do preço promocional. Todo valor conhecido foi aplicado; dados fiscais ausentes não foram assumidos como zero.</div>`;
      return `<span class="promotion-margin-value" style="background:#eef0f3;color:#526071" tabindex="0" aria-label="MC parcial ${{brl(balanceAfterKnownCost)}}, ${{percentage}} por cento; ${{missingLabel.toLocaleLowerCase('pt-BR')}}" data-promotion-margin-tip data-metrics-tip="${{encodeURIComponent(tip)}}">${{brl(balanceAfterKnownCost)}}<small>${{percentage}}%</small><small>${{skuFinance.hasCost ? 'Custo aplicado · imposto pendente' : 'Margem não apurada'}}</small></span>`;
    }}
    function promotionSimulationFinancialResult(row, item) {{
      const complete = promotionFinancialResult(row, item);
      if (complete.available) return {{...complete, partial:false}};
      const quote = row.receipt_quote || {{}};
      const price = Number(quote.price);
      const receipt = Number(quote.receipt_before_cost_tax);
      const finance = promotionSkuFinance(item);
      if (quote.available !== true || !Number.isFinite(price) || price <= 0 || !Number.isFinite(receipt) || !finance.hasCost)
        return {{available:false}};
      const profit = receipt - finance.cost;
      return {{available:true, price, receipt, cost:finance.cost, profit, margin:profit / price * 100, partial:true}};
    }}
    function promotionTableRow(item, entry, allowAction, listing = null, selection = null) {{
      // Resolve history by exact MLB, never by the parent SKU/family. Ads rows
      // can repeat a listing; only one carries its non-duplicated sales facts.
      const historyRows = typeof DATA !== 'undefined' ? (DATA.items || []).filter(candidate => String(candidate.code || '').toUpperCase() === String(item.code || '').toUpperCase()) : [];
      const history = historyRows.find(candidate => Number(candidate.units) > 0) || historyRows[0] || (typeof DATA === 'undefined' ? item : {{}});
      const units = Number(history.units);
      const revenue = Number(history.totalRevenue);
      const average = units > 0 && Number.isFinite(revenue) && revenue > 0 ? revenue / units : 0;
      const period = typeof DATA !== 'undefined' ? (DATA.meta?.onlineMode?.onlinePeriod || DATA.meta?.period || {{}}) : {{}};
      const historyLabel = period.dateFrom && period.dateTo ? `${{period.dateFrom}} a ${{period.dateTo}}` : 'período selecionado';
      const historyHtml = `<small>Média vendida: ${{average > 0 ? brl(average) : 'Sem referência de vendas'}}</small><small>${{safe(historyLabel)}}${{units > 0 ? ` · ${{units.toLocaleString('pt-BR')}} unidades` : ''}}</small><small>Última venda: ${{Number(history.lastSalePrice) > 0 ? brl(Number(history.lastSalePrice)) : 'N/D'}} · ${{safe(history.lastSaleDate || 'Data não informada')}}</small>`;
      const {{row:sourceRow, index, payout, bestPayout, bestDiscount, bestSubsidy}} = entry;
      // Campaign/group views keep a snapshot of each opportunity. Prefer the live
      // per-MLB row so an edited preview price survives the following re-render.
      const liveRows = listing ? (promotionState.get(item.code)?.data?.promotions || []) : [];
      const liveRow = listing ? liveRows.find(candidate => promotionSameOpportunity(candidate, sourceRow)) : null;
      const row = liveRow || sourceRow;
      const original = Number(row.original_price || item.currentPrice || item.lastPrice || 0);
      const allocation = promotionDiscountAllocation(row);
      const price = promotionEffectivePrice(row, item);
      const otherActivePrice = listing ? (promotionState.get(item.code)?.data?.promotions || [])
        .filter(candidate => candidate !== row && !promotionSameOpportunity(candidate, row) && ['started', 'active'].includes(String(candidate.status || '').toLowerCase()))
        .map(candidate => Number(candidate.price || candidate.buyer_price || 0))
        .filter(candidatePrice => Number.isFinite(candidatePrice) && candidatePrice > 0 && candidatePrice < price)
        .sort((a, b) => a - b)[0] : null;
      const difference = average > 0 && price > 0 ? (price / average - 1) * 100 : null;
      const band = difference == null ? 'Sem referência de vendas' : difference < -5 - 1e-9 ? 'Abaixo da média' : difference > 5 + 1e-9 ? 'Acima da média' : 'Na faixa da média';
      const tone = difference == null ? '#526071' : difference > 5 + 1e-9 ? '#b42318' : difference < -5 - 1e-9 ? '#946200' : '#344054';
      const referenceHtml = `<div class="promotion-sale-reference" style="margin-top:8px;white-space:normal"><b style="color:${{tone}}">${{band}}</b>${{difference == null ? '' : `<small>${{Math.abs(difference).toLocaleString('pt-BR',{{maximumFractionDigits:2}})}}% ${{difference < 0 ? 'abaixo' : difference > 0 ? 'acima' : 'de diferença'}} da média</small>`}}${{historyHtml}}</div>`;
      const status = String(row.status || 'status não informado');
      const active = ['started', 'active'].includes(status.toLowerCase());
      const quoteConsistent = row.receipt_quote?.available !== true || promotionQuoteMatchesPrice(row, price);
      const canJoin = allowAction && row.can_join === true && !active && quoteConsistent;
      const canUpdate = allowAction && row.can_update === true && active && quoteConsistent;
      const canRemove = allowAction && row.can_leave === true && active;
      const canCreate = allowAction && row.promotion_type === 'PRICE_DISCOUNT' && row.can_create === true && !active;
      const actionControls = canJoin || canUpdate
        ? `<div class="promotion-form"><button type="button" title="${{canUpdate ? 'Revisar preço e condições antes de confirmar a alteração' : 'Gerar prévia para revisar antes da confirmação'}}" data-promo-campaign="${{index}}" data-promo-operation="${{canUpdate ? 'update' : 'join'}}" data-promo-item="${{safe(item.code)}}">${{canUpdate ? 'Alterar' : 'Participar'}}</button>${{canRemove ? `<button type="button" class="secondary-action" title="Revisar a saída antes de confirmar" data-promo-campaign="${{index}}" data-promo-operation="remove" data-promo-item="${{safe(item.code)}}">Sair</button>` : ''}}</div>`
        : (canRemove
          ? `<button type="button" class="secondary-action" title="Revisar a saída antes de confirmar" data-promo-campaign="${{index}}" data-promo-operation="remove" data-promo-item="${{safe(item.code)}}">Sair</button>`
          : `<span class="muted">${{safe(!quoteConsistent ? 'Cotação divergente; gere uma prévia atualizada antes de aplicar.' : row.read_only_reason || 'Somente leitura')}}</span>`);
      const quote = row.receipt_quote || {{}};
      const receipt = quote.available === true ? brl(Number(quote.receipt_before_cost_tax || 0)) : 'Não calculado';
      const primaryAction = canJoin || canUpdate ? `<button type="button" data-promo-campaign="${{index}}" data-promo-operation="${{canUpdate ? 'update' : 'join'}}" data-promo-item="${{safe(item.code)}}">${{canUpdate ? 'Alterar' : 'Participar'}}</button>` : '';
      const leaveAction = canRemove ? `<button type="button" class="secondary-action" data-promo-campaign="${{index}}" data-promo-operation="remove" data-promo-item="${{safe(item.code)}}">Sair</button>` : '';
      const directState = listing ? (promotionState.get(item.code) || {{}}) : {{}};
      const directAction = canJoin
        ? `<button type="button" data-promo-direct="${{index}}" data-promo-operation="join" data-promo-item="${{safe(item.code)}}"${{directState.loading ? ' disabled' : ''}}>${{directState.loading ? 'Participando...' : 'Participar'}}</button>`
        : (canUpdate
          ? `<button type="button" data-promo-direct="${{index}}" data-promo-operation="update" data-promo-item="${{safe(item.code)}}"${{directState.loading ? ' disabled' : ''}}>${{directState.loading ? 'Alterando...' : 'Alterar'}}</button>`
          : (canRemove ? `<button type="button" class="secondary-action" data-promo-direct="${{index}}" data-promo-operation="remove" data-promo-item="${{safe(item.code)}}"${{directState.loading ? ' disabled' : ''}}>${{directState.loading ? 'Saindo...' : 'Sair'}}</button>` : ''));
      const directFeedback = directState.loading
        ? '<span class="promotion-action-status">Processando no Mercado Livre...</span>'
        : (directState.error
          ? `<span class="promotion-action-status promotion-action-error">${{safe(directState.error)}}</span>`
          : (directState.result ? '<span class="promotion-action-status promotion-action-success">Ação confirmada. Lista atualizada.</span>' : ''));
      const directReview = listing ? `${{promotionPreviewHtml(item, directState)}}${{directState.error ? `<div class="promotion-error">${{safe(directState.error)}}</div>` : ''}}${{directState.result ? '<div class="promotion-success">Operação confirmada em uma nova consulta ao Mercado Livre.</div>' : ''}}` : '';
      const dialogPrimaryAction = directState.preview ? '' : primaryAction;
      const dateDraft = promotionDateDrafts.get(`${{item.code}}:${{index}}`) || {{}};
      const action = listing && canCreate
        ? `<div class="promotion-inline-actions"><small>Período do novo desconto (até 14 dias). Não altera as datas de campanhas do Mercado Livre.</small><label>Início<input type="date" value="${{safe(dateDraft.start || promotionDate(0))}}" data-promo-row-start data-promo-item="${{safe(item.code)}}" data-promo-index="${{index}}"></label><label>Fim<input type="date" value="${{safe(dateDraft.finish || promotionDate(13))}}" data-promo-row-finish data-promo-item="${{safe(item.code)}}" data-promo-index="${{index}}"></label><button type="button" data-promo-direct="${{index}}" data-promo-operation="create" data-promo-item="${{safe(item.code)}}"${{directState.loading ? ' disabled' : ''}}>Criar desconto</button>${{directReview}}</div>`
        : listing && (canJoin || canUpdate || canRemove)
        ? `<div class="promotion-inline-actions">${{directAction}}<button type="button" class="promotion-settings-button" data-promo-config-open aria-label="Configurar promoção de ${{safe(item.code)}}" title="Configurar promoção">⚙</button>${{directFeedback}}<dialog class="promotion-config-dialog" data-promo-dialog-key="${{safe(item.code)}}:${{index}}" aria-label="Configurar promoção de ${{safe(item.code)}}"><div class="promotion-config-head"><h3>${{directState.preview ? 'Revise e confirme a promoção' : canUpdate ? 'Alterar promoção' : canJoin ? 'Participar da promoção' : 'Sair da promoção'}}</h3><button type="button" class="promotion-config-close" data-promo-config-close aria-label="Fechar">×</button></div><div class="promotion-config-body"><div class="promotion-config-product">${{productImage({{thumbnailUrl:listing.thumbnailUrl,title:listing.title}})}}<div><b>${{safe(listing.title)}}</b><span>${{safe(listing.code)}}${{listing.sku ? ` · SKU ${{safe(listing.sku)}}` : ''}}</span></div></div><div class="promotion-config-campaign">${{safe(promotionDisplayName(row))}} · ${{safe(promotionPeriod(row))}}</div><div class="promotion-config-metrics"><div><span>Preço original</span><b>${{original > 0 ? brl(original) : '—'}}</b></div><div><span>Preço promocional sugerido</span><b>${{price > 0 ? brl(price) : '—'}}</b></div><div><span>Subsídio Mercado Livre</span><b>${{allocation.meli == null ? 'N/D' : `${{allocation.meli.toLocaleString('pt-BR',{{maximumFractionDigits:2}})}}%${{allocation.meliDerived ? ' (calculado)' : ''}}`}}</b></div></div><div class="promotion-config-editor">${{primaryAction && row.action_mode !== 'join_fixed_offer' ? `<label>Preço promocional<input type="number" min="0.01" step="0.01" value="${{price || ''}}" data-promo-campaign-price="${{index}}"></label>` : `<div class="promotion-config-note">${{primaryAction ? 'Preço definido pela campanha.' : 'A saída não altera o preço nesta prévia.'}}</div>`}}<div class="promotion-config-receipt"><span>Você recebe (estim.)</span><b>${{receipt}}</b><span>${{quote.available === true ? 'Antes de custo e imposto' : safe(quote.reason || 'Tarifa ou frete não informado pelo Mercado Livre.')}}</span></div></div><div class="promotion-config-note">${{safe(promotionLimits(row))}}. A confirmação abaixo é a única etapa que aplica esta ação no Mercado Livre.</div>${{directReview}}</div><div class="promotion-config-footer"><button type="button" data-promo-config-close>${{directState.preview ? 'Rejeitar e fechar' : 'Fechar'}}</button>${{directState.preview ? '' : leaveAction}}${{dialogPrimaryAction}}</div></dialog></div>`
        : actionControls;
      const rebate = Number(row.discount_meli_boost_amount);
      const rebatePercent = Number(row.discount_meli_boosted_percentage);
      const rebateText = Number.isFinite(rebate) && rebate > 0 ? `<b>${{brl(rebate)}}</b>${{Number.isFinite(rebatePercent) && rebatePercent > 0 ? `<small>${{rebatePercent.toLocaleString('pt-BR', {{maximumFractionDigits:2}})}}%</small>` : ''}}` : '<span class="muted">—</span>';
      const classes = `${{bestPayout ? 'promotion-best-payout ' : ''}}${{bestDiscount ? 'promotion-best-discount ' : ''}}${{bestSubsidy ? 'promotion-best-subsidy' : ''}}`;
      const payoutBadge = bestPayout ? '<span class="promotion-rank">Maior recebimento estimado — confira a margem</span>' : '';
      const discountBadge = bestDiscount ? '<span class="promotion-rank">Maior desconto</span>' : '';
      const subsidyBadge = bestSubsidy ? '<span class="promotion-rank">Maior subsídio</span>' : '';
      const bulkEnabled = typeof PROMOTION_BULK_ENABLED !== 'undefined' && PROMOTION_BULK_ENABLED;
      const selectionControl = bulkEnabled && selection ? `<input class="promotion-bulk-select" type="checkbox" data-promo-bulk-select="${{safe(selection.key)}}" data-promo-scope-key="${{safe(selection.scopeKey)}}"${{selection.checked ? ' checked' : ''}} aria-label="Selecionar ${{safe(item.code)}} para prévia coletiva">` : '';
      const identity = listing ? `<div class="promotion-listing-select">${{selectionControl}}<div class="promotion-listing-identity">${{productImage({{thumbnailUrl:listing.thumbnailUrl, title:listing.title}})}}<div><b>${{safe(listing.code)}}</b><small class="promotion-listing-name">${{safe(listing.title)}}</small>${{listing.sku ? `<small class="promotion-listing-sku">SKU ${{safe(listing.sku)}}</small>` : ''}}${{listing.mlbu ? `<small>MLBU ${{safe(listing.mlbu)}}</small>` : ''}}<small class="promotion-listing-campaign">${{safe(promotionDisplayName(row))}}</small><small>${{safe(promotionPeriod(row))}}</small><span class="promotion-status ${{promotionStatusClass(row)}}">${{safe(promotionStatusLabel(row))}}</span></div></div></div>` : `<b>${{safe(promotionDisplayName(row))}}</b><small>${{safe(promotionPeriod(row))}}</small><span class="promotion-status ${{promotionStatusClass(row)}}">${{safe(promotionStatusLabel(row))}}</span>`;
      const editablePrice = canCreate || ((canJoin || canUpdate) && row.action_mode !== 'join_fixed_offer');
      const minimumPrice = Number(row.min_discounted_price);
      const maximumPrice = Number(row.max_discounted_price);
      const priceLimits = `${{Number.isFinite(minimumPrice) && minimumPrice > 0 ? ` min="${{minimumPrice}}"` : ' min="0.01"'}}${{Number.isFinite(maximumPrice) && maximumPrice > 0 ? ` max="${{maximumPrice}}"` : ''}}`;
      const financial = promotionFinancialResult(row, item);
      const simulationFinancial = promotionSimulationFinancialResult(row, item);
      const currentMargin = simulationFinancial.available && Number.isFinite(simulationFinancial.margin) ? simulationFinancial.margin : null;
      const storedTargetMargin = Number(row.target_margin);
      const targetMarginValue = Number.isFinite(storedTargetMargin) ? storedTargetMargin : currentMargin;
      const priceCell = editablePrice
        ? `<div class="promotion-price-editor"><label><span>Preço desta promoção para simular</span><input type="number"${{priceLimits}} step="0.01" value="${{price || ''}}" data-promo-campaign-price="${{index}}" data-promo-item="${{safe(item.code)}}" data-promo-operation="${{canCreate ? 'create' : canUpdate ? 'update' : 'join'}}"></label>${{otherActivePrice ? `<small>Outra promoção ativa: ${{brl(otherActivePrice)}}. <button type="button" class="secondary-action" data-promo-use-active-price="${{index}}" data-promo-item="${{safe(item.code)}}" data-promo-active-price="${{otherActivePrice}}">Simular este preço</button></small>` : ''}}<label><span>Margem para simular (%)</span><input class="promotion-target-margin" type="number" min="-99" max="99" step="0.01" value="${{targetMarginValue == null ? '' : targetMarginValue.toFixed(2)}}" data-promo-target-margin="${{index}}" data-promo-item="${{safe(item.code)}}" data-promo-operation="${{canCreate ? 'create' : canUpdate ? 'update' : 'join'}}"${{currentMargin == null ? ' disabled' : ''}}></label><span class="promotion-target-feedback" data-promo-target-feedback="${{index}}">${{currentMargin == null ? 'Cadastre custo e impostos para simular a margem.' : 'Simulação apenas: altere um campo para recalcular Você recebe e MC parcial.'}}</span><small>Nada é aplicado até abrir a revisão no botão ${{canCreate ? 'Criar desconto' : canUpdate ? 'Alterar' : 'Participar'}} e confirmar.</small><small>${{row.min_discounted_price != null || row.max_discounted_price != null ? safe(promotionLimits(row)) : ''}}</small></div>`
        : `<b>${{price > 0 ? brl(price) : '—'}}</b><small>${{active ? 'Preço promocional ativo' : 'Preço da oportunidade retornado pela API'}}</small><small>${{row.min_discounted_price != null || row.max_discounted_price != null ? safe(promotionLimits(row)) : ''}}</small>`;
      return `<tr class="${{classes}}" data-promotion-item="${{safe(item.code)}}" data-promotion-priority="${{promotionPriority(row, item).join(',')}}"><td>${{identity}}${{payoutBadge}}${{discountBadge}}</td><td class="num">${{promotionAllocationCell(allocation.meli, original, allocation.meliDerived)}}${{subsidyBadge}}</td><td class="num">${{promotionAllocationCell(allocation.seller, original, allocation.sellerDerived, allocation.sellerEstimatedFromTotal ? 'Estimado pelo total; subsídio ML não informado' : '')}}</td><td class="num">${{promotionTotalCell(row)}}</td><td class="num"><b>${{original > 0 ? brl(original) : '—'}}</b><small>Preço original</small></td><td class="num">${{priceCell}}${{referenceHtml}}</td><td class="num">${{promotionReceiptCell(row)}}</td><td class="num">${{promotionMarginCell(row, item)}}</td><td class="num">${{rebateText}}</td><td>${{action}}</td></tr>`;
    }}
    function promotionTableHtml(item, rows, allowAction = false) {{
      const ranked = promotionRankRows(item, rows);
      const listing = allowAction ? {{
        code:item.code, title:item.title || item.name || item.code,
        sku:item.sku || '', mlbu:item.userProductId || '', thumbnailUrl:item.thumbnailUrl || ''
      }} : null;
      const body = ranked.map(entry => promotionTableRow(item, entry, allowAction, listing)).join('');
      if (!body) return '<div class="detail-modal-empty">Nenhuma campanha elegível retornada.</div>';
      return promotionOrganizeTables(`<div class="promotion-table-wrap"><table class="promotion-table"><thead><tr><th>Promoção e período</th><th>Subsídio ML</th><th>Desconto vendedor</th><th>Desconto total</th><th>Preço original</th><th>Preço promocional</th><th>Você recebe (estim.)</th><th>MC parcial</th><th>Rebate ML</th><th>Ação</th></tr></thead><tbody>${{body}}</tbody></table></div>`);
    }}
    function promotionScopeLabel(item) {{
      return item.detailScope === 'family' ? 'família' : item.detailScope === 'mlbu' ? 'variação/MLBU' : item.detailScope === 'sku' ? 'SKU' : item.detailScope === 'campaign' ? 'campanha' : item.detailScope === 'account' ? 'conta' : 'grupo';
    }}
    function promotionScopeItems(item) {{
      const sources = (item.children && item.children.length) ? item.children : [item];
      const seen = new Set();
      return sources.filter(source => {{
        const code = String(source.code || '').toUpperCase();
        if (!/^MLB[0-9]+$/.test(code) || seen.has(code)) return false;
        seen.add(code);
        return true;
      }});
    }}
    function promotionScopeKey(item) {{
      if (item.promotionGuide) return `scope:guide:${{item.detailScope}}:${{item.detailId}}`;
      return `scope:${{detailKey(item)}}`;
    }}
    function promotionCampaignGroups(results) {{
      const groups = new Map();
      results.forEach(result => {{
        if (!result.data) return;
        (result.data.promotions || []).forEach((row, index) => {{
          const type = String(row.promotion_type || '').toUpperCase();
          const id = String(row.promotion_id || row.campaign_id || '').trim();
          const name = promotionDisplayName(row);
          const key = id ? `${{type}}:id:${{id}}` : `${{type}}:name:${{name.toLocaleLowerCase('pt-BR')}}:${{row.start_date || ''}}:${{row.finish_date || ''}}`;
          if (!groups.has(key)) groups.set(key, {{key, name, row, listings:[]}});
          groups.get(key).listings.push({{code:result.code, title:result.data.item?.title || result.code, mlbu:result.data.item?.user_product_id || '', row, index}});
        }});
      }});
      const sources = typeof DATA !== 'undefined' ? DATA.items || [] : [];
      return [...groups.values()].sort((a, b) => promotionCompare(a.row, b.row,
        sources.find(item => item.code === a.listings[0]?.code) || {{}},
        sources.find(item => item.code === b.listings[0]?.code) || {{}}) || a.name.localeCompare(b.name, 'pt-BR'));
    }}
    function promotionVisibleListings(state) {{
      const visibleResults = (state.results || []).filter(result => promotionMatchesScopeSearch(result, state.scopeSearch));
      const selectedCampaignKey = String(state.campaignKey || '');
      return promotionCampaignGroups(visibleResults)
        .filter(group => !selectedCampaignKey || group.key === selectedCampaignKey)
        .flatMap(group => group.listings.map(listing => ({{
          ...listing,
          campaignKey:group.key,
          campaignName:group.name,
          selectionKey:`${{group.key}}|${{listing.code}}|${{listing.index}}`
        }}))).sort((a, b) => {{
          const sources = typeof DATA !== 'undefined' ? DATA.items || [] : [];
          return a.code.localeCompare(b.code) || promotionCompare(a.row, b.row, sources.find(item => item.code === a.code) || {{}}) || a.index - b.index;
        }});
    }}
    function promotionScopeBulkToolbarHtml(state, scopeKey) {{
      if (!PROMOTION_BULK_ENABLED) return '';
      const listings = promotionVisibleListings(state);
      const selected = new Set(state.selectedListingKeys || []);
      const visibleKeys = listings.map(listing => listing.selectionKey);
      const selectedCount = visibleKeys.filter(selectionKey => selected.has(selectionKey)).length;
      return `<div class="promotion-bulk-toolbar" data-promo-bulk-group="visible"><label><input type="checkbox" data-promo-bulk-all-visible data-promo-scope-key="${{safe(scopeKey)}}"${{selectedCount === visibleKeys.length && visibleKeys.length ? ' checked' : ''}}> Selecionar os ${{num(visibleKeys.length)}} anúncios desta visão</label><label>Ação<select data-promo-bulk-operation><option value="join">Participar</option><option value="update">Alterar</option><option value="remove">Sair</option></select></label><button type="button" data-promo-bulk-preview-visible data-promo-scope-key="${{safe(scopeKey)}}"${{selectedCount ? '' : ' disabled'}}>Gerar ${{num(selectedCount)}} prévia(s)</button><span class="muted">Atua somente nos itens carregados e visíveis pelo filtro atual; nenhuma alteração é aplicada nesta etapa.</span></div>`;
    }}
    function promotionMatchesScopeSearch(result, query) {{
      const needle = String(query || '').trim().toLocaleUpperCase('pt-BR');
      if (!needle) return true;
      const item = result.data?.item || {{}};
      return [result.code, item.seller_sku, item.user_product_id, item.title]
        .some(value => String(value || '').toLocaleUpperCase('pt-BR').includes(needle));
    }}
    function promotionSkuGroups(results, sources) {{
      const sourceByCode = new Map(sources.map(source => [String(source.code || '').toUpperCase(), source]));
      const groups = new Map();
      results.forEach(result => {{
        const source = sourceByCode.get(String(result.code || '').toUpperCase()) || {{}};
        const sku = String(source.sku || result.data?.item?.seller_sku || 'SKU não informado').trim() || 'SKU não informado';
        if (!groups.has(sku)) groups.set(sku, {{sku, results:[]}});
        groups.get(sku).results.push(result);
      }});
      return [...groups.values()].sort((a, b) => a.sku.localeCompare(b.sku, 'pt-BR'));
    }}
    function promotionBulkRunUpdate(scopeKey, selectionKey, patch) {{
      const state = promotionState.get(scopeKey) || {{}};
      const bulkRun = state.bulkRun || {{items:[]}};
      const items = (bulkRun.items || []).map(item => item.selectionKey === selectionKey ? {{...item, ...patch}} : item);
      promotionStateUpdate(scopeKey, {{bulkRun:{{...bulkRun, items}}}});
    }}
    function promotionBulkSummaryHtml(state, scopeKey) {{
      if (!PROMOTION_BULK_ENABLED) return '';
      const run = state.bulkRun;
      if (!run?.items?.length) return '';
      const ready = run.items.filter(item => item.status === 'ready').length;
      const errors = run.items.filter(item => item.status === 'error').length;
      const pending = run.items.length - ready - errors;
      const readyKeys = new Set(run.items.filter(item => item.status === 'ready').map(item => item.selectionKey));
      const approvedKeys = new Set((run.approvedSelectionKeys || []).filter(key => readyKeys.has(key)));
      const stagedKeys = new Set((run.confirmation?.selectionKeys || []).filter(key => readyKeys.has(key)));
      const executionSuccess = run.items.filter(item => item.executionStatus === 'success').length;
      const executionErrors = run.items.filter(item => item.executionStatus === 'error').length;
      const executionRunning = run.items.filter(item => item.executionStatus === 'running').length;
      const executionPending = run.items.filter(item => item.executionStatus === 'pending').length;
      const actionLabel = run.operation === 'join' ? 'Participar' : run.operation === 'update' ? 'Alterar' : 'Sair';
      const rows = run.items.map(item => {{
        const status = item.executionStatus === 'success' ? 'Aplicada' : item.executionStatus === 'error' ? 'Falhou' : item.executionStatus === 'running' ? `Consultando (${{item.executionAttempt || 1}}/30)` : item.executionStatus === 'pending' ? 'Aguardando Mercado Livre' : item.status === 'ready' ? 'Prévia pronta' : item.status === 'error' ? 'Impedido' : 'Preparando';
        const statusClass = item.executionStatus === 'success' ? 'ready' : item.executionStatus === 'error' ? 'error' : item.status;
        const margin = Number.isFinite(item.margin) ? `${{brl(item.profit)}} · ${{item.margin.toLocaleString('pt-BR', {{minimumFractionDigits:2, maximumFractionDigits:2}})}}%` : 'Margem N/D';
        const approval = item.executionStatus === 'success'
          ? `<span class="muted">Confirmada no Mercado Livre</span>`
          : item.executionStatus === 'pending'
          ? `<span class="muted">Solicitação já enviada; consulte novamente sem reenviar.</span>`
          : item.status === 'ready'
          ? `<label><input type="checkbox" data-promo-bulk-approve="${{safe(item.selectionKey)}}" data-promo-scope-key="${{safe(scopeKey)}}"${{approvedKeys.has(item.selectionKey) ? ' checked' : ''}}> Aprovar para execução</label>`
          : `<span class="muted">${{safe(item.error || '')}}</span>`;
        const error = ['error','pending'].includes(item.executionStatus) ? `<span class="muted">${{safe(item.executionError || 'Falha não informada')}}</span>` : '';
        return `<div class="promotion-bulk-summary-row"><div><b>${{safe(item.code)}}</b><small>${{safe(item.sku || 'SKU não informado')}} · ${{safe(item.title || '')}}</small></div><div><span class="muted">Ação</span><b>${{safe(actionLabel)}}</b></div><div><span class="muted">Preço</span><b>${{item.price > 0 ? brl(item.price) : '—'}}</b></div><div><span class="muted">Resultado estimado</span><b>${{margin}}</b></div><div><span class="promotion-bulk-status ${{statusClass}}">${{status}}</span>${{error}}${{approval}}</div></div>`;
      }}).join('');
      const allReadyApproved = ready > 0 && approvedKeys.size === ready;
      const executionCandidates = executionErrors > 0
        ? run.items.filter(item => stagedKeys.has(item.selectionKey) && item.executionStatus === 'error').length
        : run.items.filter(item => stagedKeys.has(item.selectionKey) && !['success','pending'].includes(item.executionStatus)).length;
      const executionLabel = executionErrors > 0 ? `Repetir ${{executionCandidates}} falha(s)` : `Executar ${{executionCandidates}} promoção(ões)`;
      const executionSummary = executionSuccess || executionErrors || executionRunning || executionPending ? `${{executionSuccess}} aplicada(s), ${{executionErrors}} falha(s), ${{executionRunning}} em consulta e ${{executionPending}} aguardando retorno.` : 'Nenhuma promoção foi aplicada.';
      const execution = stagedKeys.size ? `<div class="promotion-success"><b>Lote revisado:</b> ${{stagedKeys.size}} promoção(ões) autorizada(s). ${{executionSummary}}</div>${{executionCandidates && !executionRunning ? `<div class="promotion-bulk-toolbar"><label><input type="checkbox" data-promo-bulk-execution-ack data-promo-scope-key="${{safe(scopeKey)}}"${{run.executionAcknowledged ? ' checked' : ''}}> Confirmo a aplicação destas promoções no Mercado Livre</label><button class="promotion-confirm" type="button" data-promo-bulk-execute data-promo-scope-key="${{safe(scopeKey)}}"${{run.executionAcknowledged ? '' : ' disabled'}}>${{executionLabel}}</button><span class="muted">Execução em segundo plano por pequenos lotes; falhas não interrompem nem repetem os itens já confirmados.</span></div>` : ''}}` : '';
      const controls = executionSuccess || executionErrors || executionRunning || executionPending ? '' : `<div class="promotion-bulk-toolbar"><label><input type="checkbox" data-promo-bulk-approve-all data-promo-scope-key="${{safe(scopeKey)}}"${{allReadyApproved ? ' checked' : ''}}${{ready ? '' : ' disabled'}}> Aprovar todas as prévias válidas</label><button type="button" data-promo-bulk-stage-confirm data-promo-scope-key="${{safe(scopeKey)}}"${{approvedKeys.size ? '' : ' disabled'}}>Confirmar ${{approvedKeys.size}} para próxima etapa</button><span class="muted">Esta confirmação apenas forma o lote; ainda não envia nada ao Mercado Livre.</span></div>`;
      return `<div class="promotion-bulk-summary"><div class="promotion-bulk-summary-head"><div><b>Resumo das prévias coletivas</b><div class="muted">${{safe(run.campaignName || 'Campanha')}} · revise cada MLB antes de formar o lote.</div></div><div><b>${{ready}} pronta(s)</b> · ${{errors}} impedida(s) · ${{pending}} em processamento</div></div>${{controls}}${{execution}}<div class="promotion-bulk-summary-list">${{rows}}</div></div>`;
    }}
    function promotionMarginRecommendations(results, sources, target, campaignKey = '', query = '') {{
      const sourceByCode = new Map(sources.map(source => [String(source.code || '').toUpperCase(), source]));
      const groups = promotionCampaignGroups(results.filter(result => promotionMatchesScopeSearch(result, query)));
      const candidates = [];
      let blocked = 0;
      let belowTarget = 0;
      let unavailable = 0;
      groups.filter(group => !campaignKey || group.key === campaignKey).forEach(group => group.listings.forEach(listing => {{
        if (/COUPON|FOLLOWER|ABANDONED/.test(String(listing.row.promotion_type || '').toUpperCase())) return;
        const source = sourceByCode.get(listing.code) || {{}};
        const active = ['started','active'].includes(String(listing.row.status || '').toLowerCase());
        if (active || listing.row.can_join !== true) {{ unavailable += 1; return; }}
        const financial = promotionFinancialResult(listing.row, source);
        if (!financial.available) {{ blocked += 1; return; }}
        const sku = String(source?.sku || '').trim();
        const skuTarget = Number((typeof financeProfile !== 'undefined' && financeProfile.fiscalBySku || {{}})[sku]?.promotionMinimumMargin);
        const effectiveTarget = Number.isFinite(skuTarget) ? Math.max(target, skuTarget) : target;
        if (financial.margin < effectiveTarget) {{ belowTarget += 1; return; }}
        candidates.push({{
          code:listing.code, campaignKey:group.key, campaignName:group.name, index:listing.index,
          selectionKey:`${{group.key}}|${{listing.code}}|${{listing.index}}`,
          receipt:financial.receipt, profit:financial.profit, margin:financial.margin, effectiveTarget,
          flexActive:financial.flexActive === true,
          flexAvailable:financial.flexAvailable === true,
          flexMargin:financial.flexAvailable ? financial.flexMargin : null
        }});
      }}));
      const bestByListing = new Map();
      candidates.forEach(candidate => {{
        const current = bestByListing.get(candidate.code);
        if (!current || candidate.receipt > current.receipt || (candidate.receipt === current.receipt && candidate.profit > current.profit))
          bestByListing.set(candidate.code, candidate);
      }});
      const recommended = [...bestByListing.values()].sort((a, b) => b.receipt - a.receipt || b.profit - a.profit || a.code.localeCompare(b.code));
      const flexAlerts = recommended.filter(candidate => candidate.flexActive && candidate.flexAvailable && candidate.flexMargin < candidate.effectiveTarget).length;
      const flexPending = recommended.filter(candidate => candidate.flexActive && !candidate.flexAvailable).length;
      return {{recommended, qualifying:candidates.length, blocked, belowTarget, unavailable, flexAlerts, flexPending}};
    }}
    function promotionRecommendationHtml(recommendation, scopeKey, target, campaignKey, selectedListingKeys = []) {{
      if (!PROMOTION_BULK_ENABLED) return '';
      const count = recommendation.recommended.length;
      const selected = new Set(selectedListingKeys || []);
      const selectedRecommended = recommendation.recommended.filter(item => selected.has(item.selectionKey)).length;
      const context = campaignKey ? 'na campanha selecionada' : 'entre as campanhas carregadas';
      return `<div class="promotion-recommendation"><div class="promotion-recommendation-head"><div><b>Seleção consultiva por margem</b><div class="muted">Analisa oportunidades com ação Participar disponível, usa envio tradicional e escolhe, para cada MLB, o maior valor líquido recebido ${{context}}. Flex aparece apenas como alerta e não reprova a promoção.</div></div><div><button type="button" data-promo-recommend data-promo-scope-key="${{safe(scopeKey)}}"${{count ? '' : ' disabled'}}>Selecionar ${{num(count)}} recomendada(s)</button> <button type="button" data-promo-recommend-preview data-promo-scope-key="${{safe(scopeKey)}}"${{selectedRecommended ? '' : ' disabled'}}>Gerar ${{num(selectedRecommended)}} prévia(s) consultiva(s)</button></div></div><div class="promotion-recommendation-stats"><span><b>${{num(count)}}</b> recomendada(s)</span><span><b>${{num(recommendation.qualifying)}}</b> acima de ${{target.toLocaleString('pt-BR')}}%</span><span><b>${{num(recommendation.belowTarget)}}</b> abaixo da meta</span><span><b>${{num(recommendation.blocked)}}</b> sem cálculo completo</span><span><b>${{num(recommendation.unavailable)}}</b> sem ação Participar</span><span><b>${{num(recommendation.flexAlerts)}}</b> alerta(s) Flex abaixo da meta</span><span><b>${{num(recommendation.flexPending)}}</b> Flex pendente(s)</span></div><div class="muted" style="margin-top:8px">Selecionar apenas marca as linhas. Gerar prévias consulta e assina cada proposta individualmente, mas não confirma nem aplica nenhuma promoção.</div></div>`;
    }}
    function promotionScopePanelHtml(item) {{
      const sources = promotionScopeItems(item);
      const key = promotionScopeKey(item);
      const state = promotionState.get(key) || {{}};
      const label = promotionScopeLabel(item);
      if (state.loading) return `<div class="promotion-panel"><h4>Promoções da ${{safe(label)}}</h4><div class="muted">Consultando ${{num(sources.length)}} anúncio(s) individualmente...</div></div>`;
      if (!state.results) return `<div class="promotion-panel"><h4>Promoções da ${{safe(label)}}</h4><div class="muted">Consulta em lote de ${{num(sources.length)}} MLB(s). Cada ação fica vinculada ao MLB exibido na própria linha e é enviada ao clicar no botão correspondente.</div><button type="button" data-promo-load-scope="${{safe(key)}}" data-promo-scope-codes="${{safe(sources.map(source => String(source.code || '').toUpperCase()).join(','))}}">Consultar promoções da ${{safe(label)}}</button>${{state.error ? `<div class="promotion-error">${{safe(state.error)}}</div>` : ''}}</div>`;
      const view = state.view || 'hybrid';
      const searchQuery = String(state.scopeSearch || '');
      const visibleResults = state.results.filter(result => promotionMatchesScopeSearch(result, searchQuery));
      const selector = `<div class="promotion-scope-search"><label>Filtrar anúncios carregados<input type="search" value="${{safe(searchQuery)}}" placeholder="SKU, MLB, MLBU ou título" data-promo-scope-search data-promo-scope-key="${{safe(key)}}"></label><span class="muted">${{num(visibleResults.length)}} de ${{num(state.results.length)}} carregados correspondem ao filtro.</span></div><div class="promotion-scope-view" aria-label="Visualizar promoções por"><button type="button" data-promo-scope-view="campaign" data-promo-scope-key="${{safe(key)}}" aria-pressed="${{view === 'campaign'}}">Campanha</button><button type="button" data-promo-scope-view="sku" data-promo-scope-key="${{safe(key)}}" aria-pressed="${{view === 'sku'}}">SKU</button><button type="button" data-promo-scope-view="hybrid" data-promo-scope-key="${{safe(key)}}" aria-pressed="${{view === 'hybrid'}}">Híbrida</button><button type="button" data-promo-scope-view="listing" data-promo-scope-key="${{safe(key)}}" aria-pressed="${{view === 'listing'}}">Anúncio/variação</button></div>`;
      const allCampaignGroups = promotionCampaignGroups(state.results);
      const campaignGroups = promotionCampaignGroups(visibleResults);
      const selectedCampaignKey = String(state.campaignKey || '');
      const selectedListingKeys = new Set(state.selectedListingKeys || []);
      const bulkSummary = promotionBulkSummaryHtml(state, key);
      const recommendation = promotionMarginRecommendations(state.results, sources, promotionMarginTarget, selectedCampaignKey, searchQuery);
      const recommendationHtml = promotionRecommendationHtml(recommendation, key, promotionMarginTarget, selectedCampaignKey, state.selectedListingKeys || []);
      const scopeBulkToolbar = promotionScopeBulkToolbarHtml(state, key);
      const campaignInventory = `<div class="promotion-option"><h5>Campanhas encontradas neste grupo</h5><div class="muted">Selecione uma campanha para ver somente os anúncios vinculados a ela.</div><div class="promotion-card-grid"><button type="button" class="promotion-campaign-card" data-promo-campaign-filter="" data-promo-scope-key="${{safe(key)}}" aria-pressed="${{!selectedCampaignKey}}"><b>Todas as campanhas</b><span class="muted">${{num(allCampaignGroups.length)}} campanha(s)</span></button>${{allCampaignGroups.map(group => `<button type="button" class="promotion-campaign-card" data-promo-campaign-filter="${{safe(group.key)}}" data-promo-scope-key="${{safe(key)}}" aria-pressed="${{selectedCampaignKey === group.key}}"><b>${{safe(group.name)}}</b><span class="muted">${{safe(promotionStatusLabel(group.row))}} · ${{num(group.listings.length)}} anúncio(s) carregado(s)</span><span class="muted">${{safe(promotionPeriod(group.row))}}</span></button>`).join('')}}</div></div>`;
      const results = visibleResults.map(result => {{
        const title = result.data?.item?.title || result.code;
        if (result.error) return `<div class="promotion-option"><b>${{safe(result.code)}}</b><p class="muted">${{safe(title)}}</p><div class="promotion-error">${{safe(result.error)}}</div></div>`;
        const sourceItem = sources.find(candidate => String(candidate.code || '').toUpperCase() === result.code) || {{}};
        const source = {{...item, ...sourceItem, code:result.code, currentPrice:result.data?.item?.price || item.currentPrice}};
        const individualState = promotionState.get(result.code) || {{}};
        const listingRows = promotionVisibleListings(state).filter(listing => listing.code === result.code).map(listing => {{
          const entry = {{row:listing.row, index:listing.index, payout:promotionReceiptValue(listing.row), bestPayout:false, bestDiscount:false, bestSubsidy:false}};
          return promotionTableRow(source, entry, true, {{...listing, sku:source.sku || result.data?.item?.seller_sku || '', thumbnailUrl:source.thumbnailUrl || ''}}, {{key:listing.selectionKey, scopeKey:key, checked:selectedListingKeys.has(listing.selectionKey)}});
        }}).join('');
        const table = listingRows ? `<div class="promotion-table-wrap"><table class="promotion-table"><thead><tr><th>Anúncio/variação</th><th>Subsídio ML</th><th>Desconto vendedor</th><th>Desconto total</th><th>Preço original</th><th>Preço promocional</th><th>Você recebe (estim.)</th><th>MC parcial</th><th>Rebate ML</th><th>Ação</th></tr></thead><tbody>${{listingRows}}</tbody></table></div>` : '<div class="detail-modal-empty">Nenhuma campanha corresponde ao filtro atual.</div>';
        return `<div class="promotion-option" data-promotion-item="${{safe(result.code)}}"><b>${{safe(result.code)}}</b><p class="muted">Ação sempre será aplicada somente neste MLB: ${{safe(title)}}</p>${{promotionWriteAccessHtml(result.data)}}${{table}}${{promotionPreviewHtml(source, individualState)}}${{individualState.result ? '<div class="promotion-success">Operação confirmada em uma nova consulta ao Mercado Livre.</div>' : ''}}${{individualState.error ? `<div class="promotion-error">${{safe(individualState.error)}}</div>` : ''}}</div>`;
      }}).join('');
      const byCampaign = campaignGroups.filter(group => !selectedCampaignKey || group.key === selectedCampaignKey).map(group => {{
        const listings = group.listings.sort((a, b) => (a.mlbu || '').localeCompare(b.mlbu || '', 'pt-BR') || a.code.localeCompare(b.code, 'pt-BR'));
        const body = listings.map(listing => {{
          const sourceItem = sources.find(source => String(source.code).toUpperCase() === listing.code) || {{}};
          listing = {{...listing, sku:sourceItem.sku || '', thumbnailUrl:sourceItem.thumbnailUrl || '', mlbu:sourceItem.userProductId || listing.mlbu}};
          const source = {{...item, ...sourceItem, code:listing.code, currentPrice:state.results.find(result => result.code === listing.code)?.data?.item?.price || item.currentPrice}};
          const individualState = promotionState.get(listing.code) || {{}};
          const entry = {{row:listing.row, index:listing.index, payout:promotionReceiptValue(listing.row), bestPayout:false, bestDiscount:false, bestSubsidy:false}};
          const selectionKey = `${{group.key}}|${{listing.code}}|${{listing.index}}`;
          return promotionTableRow(source, entry, true, listing, {{key:selectionKey, scopeKey:key, checked:selectedListingKeys.has(selectionKey)}});
        }}).join('');
        return `<div class="promotion-option"><h5>${{safe(group.name)}}</h5><div class="muted">${{safe(promotionPeriod(group.row))}} · ${{num(listings.length)}} anúncio(s)</div><div class="promotion-table-wrap"><table class="promotion-table"><thead><tr><th>Anúncio/variação</th><th>Subsídio ML</th><th>Desconto vendedor</th><th>Desconto total</th><th>Preço original</th><th>Preço promocional</th><th>Você recebe (estim.)</th><th>MC parcial</th><th>Rebate ML</th><th>Ação</th></tr></thead><tbody>${{body}}</tbody></table></div></div>`;
      }}).join('') || '<div class="detail-modal-empty">Nenhuma campanha retornada para os anúncios consultados.</div>';
      const bySku = promotionSkuGroups(visibleResults, sources).map(group => {{
        const skuResults = group.results.filter(result => result.data);
        const campaignCards = promotionCampaignGroups(skuResults).map(campaign => `<div class="promotion-campaign-card"><b>${{safe(campaign.name)}}</b><span class="muted">${{num(campaign.listings.length)}} anúncio(s)</span></div>`).join('');
        const listingPanels = skuResults.map(result => {{
          const sourceItem = sources.find(source => String(source.code || '').toUpperCase() === result.code) || {{}};
          const source = {{...item, ...sourceItem, code:result.code, currentPrice:result.data?.item?.price || item.currentPrice}};
          const rows = promotionVisibleListings(state).filter(listing => listing.code === result.code).map(listing => {{
            const entry = {{row:listing.row, index:listing.index, payout:promotionReceiptValue(listing.row), bestPayout:false, bestDiscount:false, bestSubsidy:false}};
            return promotionTableRow(source, entry, true, {{...listing, sku:group.sku, thumbnailUrl:source.thumbnailUrl || ''}}, {{key:listing.selectionKey, scopeKey:key, checked:selectedListingKeys.has(listing.selectionKey)}});
          }}).join('');
          return `<div class="promotion-hybrid-sku"><h6>${{safe(result.code)}} · ${{safe(result.data?.item?.title || '')}}</h6><div class="promotion-table-wrap"><table class="promotion-table"><thead><tr><th>Anúncio/variação</th><th>Subsídio ML</th><th>Desconto vendedor</th><th>Desconto total</th><th>Preço original</th><th>Preço promocional</th><th>Você recebe (estim.)</th><th>MC parcial</th><th>Rebate ML</th><th>Ação</th></tr></thead><tbody>${{rows}}</tbody></table></div></div>`;
        }}).join('');
        const errors = group.results.filter(result => result.error).map(result => `<div class="promotion-error">${{safe(result.code)}}: ${{safe(result.error)}}</div>`).join('');
        return `<div class="promotion-option"><h5>SKU ${{safe(group.sku)}}</h5><div class="promotion-card-grid">${{campaignCards || '<span class="muted">Nenhuma campanha encontrada.</span>'}}</div>${{listingPanels}}${{errors}}</div>`;
      }}).join('');
      const hybrid = campaignGroups.filter(group => !selectedCampaignKey || group.key === selectedCampaignKey).map(group => {{
        const skuMap = new Map();
        group.listings.forEach(listing => {{
          const source = sources.find(candidate => String(candidate.code || '').toUpperCase() === listing.code) || {{}};
          const sku = String(source.sku || 'SKU não informado');
          if (!skuMap.has(sku)) skuMap.set(sku, []);
          skuMap.get(sku).push({{...listing, source}});
        }});
        const skuBlocks = [...skuMap.entries()].sort((a, b) => a[0].localeCompare(b[0], 'pt-BR')).map(([sku, listings]) => {{
          const rows = listings.map(listing => {{
            const source = {{...item, ...listing.source, code:listing.code, currentPrice:state.results.find(result => result.code === listing.code)?.data?.item?.price || item.currentPrice}};
            const entry = {{row:listing.row, index:listing.index, payout:promotionReceiptValue(listing.row), bestPayout:false, bestDiscount:false, bestSubsidy:false}};
            const selectionKey = `${{group.key}}|${{listing.code}}|${{listing.index}}`;
            return promotionTableRow(source, entry, true, {{...listing, sku, thumbnailUrl:listing.source.thumbnailUrl || ''}}, {{key:selectionKey, scopeKey:key, checked:selectedListingKeys.has(selectionKey)}});
          }}).join('');
          return `<div class="promotion-hybrid-sku"><h6>SKU ${{safe(sku)}} · ${{num(listings.length)}} anúncio(s)</h6><div class="promotion-table-wrap"><table class="promotion-table"><thead><tr><th>Anúncio/variação</th><th>Subsídio ML</th><th>Desconto vendedor</th><th>Desconto total</th><th>Preço original</th><th>Preço promocional</th><th>Você recebe (estim.)</th><th>MC parcial</th><th>Rebate ML</th><th>Ação</th></tr></thead><tbody>${{rows}}</tbody></table></div></div>`;
        }}).join('');
        return `<div class="promotion-option"><h5>${{safe(group.name)}}</h5><div class="muted">${{safe(promotionPeriod(group.row))}} · campanha → SKU → MLB</div>${{skuBlocks}}</div>`;
      }}).join('') || '<div class="detail-modal-empty">Nenhuma campanha retornada para os anúncios consultados.</div>';
      const failures = visibleResults.filter(result => result.error).map(result => `<div class="promotion-error">${{safe(result.code)}}: ${{safe(result.error)}}</div>`).join('');
      const accessNotices = state.results.filter(result => result.data).map(result => {{
        const access = result.data?.promotion_write_access || {{}};
        return access.allowed === false || access.status === 'unknown' || access.allowed === null
          ? `<div class="promotion-option"><b>${{safe(result.code)}}</b>${{promotionWriteAccessHtml(result.data)}}</div>`
          : '';
      }}).join('');
      const content = promotionOrganizeTables(view === 'campaign' ? byCampaign : view === 'sku' ? bySku : view === 'hybrid' ? hybrid : results);
      const loaded = Number(state.results.length || 0);
      const total = Number(state.sourceTotal || loaded);
      const pagination = item.detailScope === 'campaign'
        ? `<div class="promotion-bulk-toolbar"><span><b>${{num(loaded)}}</b> anúncio(s) carregado(s)${{total > loaded ? ` de ${{num(total)}}` : ''}}.</span>${{state.nextSearchAfter ? `<button type="button" data-promo-campaign-more data-promo-scope-key="${{safe(key)}}"${{state.loadingMore ? ' disabled' : ''}}>${{state.loadingMore ? 'Carregando...' : 'Carregar próximos anúncios'}}</button>` : ''}}</div>`
        : '';
      return `<div class="promotion-panel"><h4>Promoções da ${{safe(label)}}</h4><div class="muted">Consulta concluída por MLB. Preços, subsídios e ações são individuais para cada anúncio.</div>${{campaignInventory}}${{selector}}${{pagination}}${{scopeBulkToolbar}}${{recommendationHtml}}${{bulkSummary}}<div class="promotion-panel-grid promotion-scope-list">${{accessNotices}}${{content}}${{failures}}</div></div>`;
    }}
    function promotionPanelHtml(item) {{
      const code = String(item.code || '').toUpperCase();
      const state = promotionState.get(code) || {{}};
      if (state.loading) return `<div class="promotion-panel" data-promotion-item="${{safe(code)}}"><h4>Promocoes do Mercado Livre</h4><div class="muted">Consultando elegibilidade e limites atuais...</div></div>`;
      if (!state.data) return `<div class="promotion-panel" data-promotion-item="${{safe(code)}}"><h4>Promocoes do Mercado Livre</h4><div class="muted">Consulte as campanhas elegiveis e os limites atuais antes de gerar uma previa.</div><button type="button" data-promo-load="${{safe(code)}}">Consultar promocoes</button>${{state.error ? `<div class="promotion-error">${{safe(state.error)}}</div>` : ''}}</div>`;
      const data = state.data;
      const campaigns = promotionTableHtml(item, data.promotions || [], true);
      const customAllowed = data.can_create_price_discount === true;
      const custom = `<div class="promotion-option"><b>Criar desconto proprio</b><p class="muted">Desconto individual: minimo 5%, menor que 80% e duracao maxima de 14 dias.</p>${{customAllowed
        ? `<div class="promotion-form"><label>Preco promocional<input type="number" min="0.01" step="0.01" value="${{Number(item.suggestedTestPrice || 0) || ''}}" data-promo-custom-price></label><label>Inicio<input type="date" value="${{promotionDate(0)}}" data-promo-start></label><label>Fim<input type="date" value="${{promotionDate(13)}}" data-promo-finish></label><button type="button" data-promo-custom="${{safe(code)}}">Criar desconto</button></div>`
        : `<div class="muted">Indisponivel: ${{safe(data.price_discount_read_only_reason || 'o anuncio nao atende aos requisitos atuais')}}.</div>`}}</div>`;
      const sellerCampaign = `<div class="promotion-option"><b>Criar campanha do vendedor</b><p class="muted">Cria uma campanha flexível de até 14 dias. Após confirmá-la, atualize as oportunidades e escolha o preço para incluir este anúncio.</p><div class="promotion-form"><label>Nome<input type="text" maxlength="80" data-promo-campaign-name></label><label>Início<input type="date" value="${{promotionDate(0)}}" data-promo-campaign-start></label><label>Fim<input type="date" value="${{promotionDate(13)}}" data-promo-campaign-finish></label><button type="button" data-promo-create-campaign="${{safe(code)}}">Gerar prévia da campanha</button></div></div>`;
      return `<div class="promotion-panel" data-promotion-item="${{safe(code)}}"><h4>Promoções do Mercado Livre</h4><div class="muted">Conta e anúncio validados: ${{safe(data.item?.title || code)}}; preço atual ${{promotionMoney(data.item?.price)}}. Clique em Participar, Alterar ou Sair para abrir a revisão local antes da aplicação no Mercado Livre.</div>${{promotionWriteAccessHtml(data)}}${{campaigns}}<div class="promotion-panel-grid">${{custom}}${{sellerCampaign}}</div></div>`;
    }}
    async function promotionApiRequest(path, method = 'GET', body = null) {{
      const options = {{ method, headers: {{'Accept':'application/json'}} }};
      if (method !== 'GET') {{
        options.headers['Content-Type'] = 'application/json';
        options.headers['X-Promotion-CSRF'] = DATA.promotionApi?.csrfToken || '';
        options.body = JSON.stringify(body || {{}});
      }}
      const response = await fetch(path, options);
      const payload = await response.json().catch(() => ({{}}));
      if (!response.ok || payload.ok === false) {{
        const contractDetail = payload.error === 'agent_response_not_json'
          ? ` Código: ${{payload.error}}; agente HTTP ${{payload.upstream_status || response.status}}; tipo ${{payload.upstream_content_type || 'indisponível'}}.`
          : '';
        const error = new Error(`${{payload.message || payload.error || `Falha HTTP ${{response.status}}`}}${{contractDetail}}`);
        error.code = payload.error || '';
        error.status = response.status;
        error.payload = payload;
        throw error;
      }}
      return payload;
    }}
    function promotionConfirmationMatches(data, preview) {{
      const summary = preview?.summary || {{}};
      const action = String(summary.action || 'join').toLowerCase();
      const promotionId = String(summary.promotion_id || '');
      const promotionType = String(summary.promotion_type || '').toUpperCase();
      const expectedPrice = Number(summary.deal_price || 0);
      const rows = Array.isArray(data?.promotions) ? data.promotions : [];
      const matchesIdentity = row => (!promotionId || String(row.promotion_id || '') === promotionId)
        && (!promotionType || String(row.promotion_type || '').toUpperCase() === promotionType);
      if (action === 'remove') return !rows.some(row => matchesIdentity(row) && ['started','active','pending','programmed','scheduled'].includes(String(row.status || '').toLowerCase()));
      return rows.some(row => {{
        if (!matchesIdentity(row) || !['started','active','pending','programmed','scheduled'].includes(String(row.status || '').toLowerCase())) return false;
        const observedPrice = Number(row.price || row.deal_price || 0);
        return !(expectedPrice > 0 && observedPrice > 0) || Math.abs(expectedPrice - observedPrice) <= 0.01;
      }});
    }}
    function promotionMergeFreshData(previousData, freshData) {{
      const previousRows = Array.isArray(previousData?.promotions) ? previousData.promotions : [];
      const freshRows = Array.isArray(freshData?.promotions) ? freshData.promotions : [];
      return {{...freshData, promotions:freshRows.map(fresh => {{
        const previous = previousRows.find(candidate => promotionSameOpportunity(candidate, fresh)) || {{}};
        return {{...previous, ...fresh, preview_price:null, target_margin:null, name:fresh.name || previous.name, start_date:fresh.start_date || previous.start_date, finish_date:fresh.finish_date || previous.finish_date}};
      }})}};
    }}
    function promotionPropagateFreshData(code, freshData) {{
      const normalized = String(code || '').toUpperCase();
      promotionState.forEach((state, key) => {{
        if (!Array.isArray(state.results)) return;
        let changed = false;
        const results = state.results.map(result => {{
          if (String(result.code || '').toUpperCase() !== normalized) return result;
          changed = true;
          return {{...result, data:promotionMergeFreshData(result.data || {{}}, freshData)}};
        }});
        if (changed) promotionState.set(key, {{...state, results}});
      }});
      return promotionMergeFreshData(promotionState.get(code)?.data || {{}}, freshData);
    }}
    async function waitForPromotionConfirmation(code, preview, onAttempt = null) {{
      const maxAttempts = 30;
      let lastError = null;
      for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {{
        if (onAttempt) onAttempt(attempt, maxAttempts);
        if (attempt > 1) await new Promise(resolve => setTimeout(resolve, 2000));
        try {{
          const data = await promotionApiRequest(`/api/promotions?item_id=${{encodeURIComponent(code)}}`);
          if (promotionConfirmationMatches(data, preview)) return {{confirmed:true, data, attempt, maxAttempts}};
        }} catch (error) {{
          lastError = error;
        }}
      }}
      return {{confirmed:false, attempt:maxAttempts, maxAttempts, error:lastError}};
    }}
    async function pollPromotionConfirmation(code, preview, firstResult = null) {{
      const outcome = await waitForPromotionConfirmation(code, preview, (attempt, maxAttempts) => {{
        promotionStateUpdate(code, {{loading:false, confirmation:{{status:'processing', attempt, maxAttempts}}, error:'', result:null}});
      }});
      if (outcome.confirmed) {{
        activePromotionConfigKey = null;
        const freshData = promotionPropagateFreshData(code, outcome.data);
        promotionStateUpdate(code, {{loading:false, data:freshData, preview:null, result:firstResult || {{ok:true}}, confirmation:{{status:'approved', attempt:outcome.attempt}}, error:''}});
        loadPromotionAudit();
        return true;
      }}
      promotionStateUpdate(code, {{loading:false, confirmation:{{status:'pending', attempt:outcome.attempt}}, error:'A solicitação continua aguardando confirmação do Mercado Livre. Não envie novamente; consulte o estado mais tarde.'}});
      return false;
    }}
    function restorePromotionConfigDialog() {{
      if (!activePromotionConfigKey) return;
      const dialog = [...document.querySelectorAll('dialog.promotion-config-dialog')].find(candidate => candidate.dataset.promoDialogKey === activePromotionConfigKey);
      if (dialog && !dialog.open) dialog.showModal();
    }}
    function promotionStateUpdate(code, patch, preservePriceIndex = null) {{
      const priceInputs = () => [...document.querySelectorAll('[data-promo-campaign-price]')].filter(input => input.dataset.promoItem === code && Number(input.dataset.promoCampaignPrice) === preservePriceIndex);
      const anchorTop = preservePriceIndex == null ? null : priceInputs()[0]?.getBoundingClientRect().top;
      promotionState.set(code, {{...(promotionState.get(code) || {{}}), ...patch}});
      renderTable();
      if (activeDetailKey) renderDetailModal();
      if (promotionGuideItem && (code === promotionGuideItem.code || code === promotionScopeKey(promotionGuideItem) || promotionScopeItems(promotionGuideItem).some(item => item.code === code))) renderPromotionGuide();
      restorePromotionConfigDialog();
      if (anchorTop != null) {{
        const nextTop = priceInputs()[0]?.getBoundingClientRect().top;
        if (nextTop != null) window.scrollBy(0, nextTop - anchorTop);
      }}
    }}
    function resolvePromotionGuideItem(raw, items) {{
      const query = String(raw || '').trim().toUpperCase();
      if (!query) return {{error:'Informe um SKU, MLB, MLBU ou código de família.'}};
      const exactSku = items.filter(item => String(item.sku || '').trim().toUpperCase() === query);
      if (exactSku.length) return {{item:{{promotionGuide:true, detailScope:'sku', detailId:query, code:`SKU:${{query}}`, sku:query, children:exactSku}}}};
      const digits = query.replace(/^(?:MLBU|MLB|FAM[IÍ]LIA|FAMILY)\\s*[-:#]?\\s*/i, '');
      if (!/^[0-9]+$/.test(digits)) return {{error:'SKU não encontrado na análise atual. Confira o código exato ou informe MLB, MLBU ou família.'}};
      const family = query.startsWith('MLB') ? [] : items.filter(item => String(item.familyId || '') === digits);
      const mlbu = query.startsWith('MLB') && !query.startsWith('MLBU') ? [] : items.filter(item => String(item.userProductId || '') === digits);
      if (query.startsWith('MLBU') && !mlbu.length || /^(?:FAM[IÍ]LIA|FAMILY)/.test(query) && !family.length)
        return {{error:'Esse grupo não foi encontrado nos anúncios da análise atual.'}};
      if (family.length) return {{item:{{promotionGuide:true, detailScope:'family', detailId:digits, code:digits, children:family}}}};
      if (mlbu.length) return {{item:{{promotionGuide:true, detailScope:'mlbu', detailId:digits, code:digits, children:mlbu}}}};
      const code = `MLB${{digits}}`;
      const direct = items.find(item => String(item.code || '').trim().toUpperCase() === code);
      return {{item:direct ? {{...direct}} : {{code}}}};
    }}
    function renderPromotionCampaignCatalog() {{
      const target = document.getElementById('promotionAccountCampaigns');
      if (!target) return;
      if (promotionCampaignCatalog.loading) {{
        target.innerHTML = '<div class="muted">Carregando campanhas diretamente do Mercado Livre...</div>';
        return;
      }}
      if (promotionCampaignCatalog.error) {{
        target.innerHTML = `<div class="promotion-error">${{safe(promotionCampaignCatalog.error)}}</div><button type="button" data-promo-catalog-retry>Tentar novamente</button>`;
        return;
      }}
      if (!promotionCampaignCatalog.loaded) {{
        target.innerHTML = '<span class="muted">Abra a guia Promoções para carregar as campanhas.</span>';
        return;
      }}
      if (!promotionCampaignCatalog.campaigns.length) {{
        target.innerHTML = '<div class="detail-modal-empty">O Mercado Livre não retornou campanhas para esta conta.</div>';
        return;
      }}
      target.innerHTML = `<div class="promotion-card-grid">${{promotionCampaignCatalog.campaigns.map(campaign => {{
        const eligible = campaign.eligible_count == null ? 'N/D' : num(campaign.eligible_count);
        const participating = campaign.participating_count == null ? 'N/D' : num(campaign.participating_count);
        return `<button type="button" class="promotion-campaign-card" data-account-promotion-id="${{safe(campaign.promotion_id)}}" data-account-promotion-type="${{safe(campaign.promotion_type)}}" aria-pressed="false"><b>${{safe(campaign.name || promotionFriendlyType(campaign))}}</b><span class="promotion-status ${{promotionStatusClass(campaign)}}">${{safe(promotionStatusLabel(campaign))}}</span><span class="promotion-campaign-counts"><span>Elegíveis: ${{eligible}}</span><span>Participando: ${{participating}}</span></span><span class="muted">${{safe(promotionPeriod(campaign))}}</span></button>`;
      }}).join('')}}</div>`;
    }}
    async function loadPromotionCampaignCatalog(force = false) {{
      if (promotionCampaignCatalog.loading || (promotionCampaignCatalog.loaded && !force)) return;
      promotionCampaignCatalog = {{...promotionCampaignCatalog, loading:true, error:''}};
      renderPromotionCampaignCatalog();
      try {{
        let data;
        try {{
          data = await promotionApiRequest('/api/promotions/campaigns');
        }} catch (firstError) {{
          // Render may answer HTML while agente-ml is waking up. Retry this
          // read-only request once before showing the diagnostic to the user.
          await new Promise(resolve => setTimeout(resolve, 800));
          data = await promotionApiRequest('/api/promotions/campaigns');
        }}
        promotionCampaignCatalog = {{loading:false, loaded:true, campaigns:Array.isArray(data.campaigns) ? data.campaigns : [], error:''}};
      }} catch (error) {{
        promotionCampaignCatalog = {{loading:false, loaded:true, campaigns:[], error:error.message}};
      }}
      renderPromotionCampaignCatalog();
    }}
    async function openPromotionAccountCampaign(button) {{
      const promotionId = String(button.dataset.accountPromotionId || '');
      const promotionType = String(button.dataset.accountPromotionType || '');
      const campaign = promotionCampaignCatalog.campaigns.find(candidate => String(candidate.promotion_id) === promotionId && String(candidate.promotion_type) === promotionType);
      if (!campaign) return;
      button.disabled = true;
      const originalLabel = button.innerHTML;
      button.innerHTML = `<b>${{safe(campaign.name || promotionId)}}</b><span class="muted">Carregando anúncios...</span>`;
      try {{
        const data = await promotionApiRequest(`/api/promotions/campaign-items?promotion_id=${{encodeURIComponent(promotionId)}}&promotion_type=${{encodeURIComponent(promotionType)}}`);
        const page = promotionCampaignPage(data, campaign);
        promotionGuideItem = {{promotionGuide:true, detailScope:'campaign', detailId:`${{promotionType}}:${{promotionId}}`, campaignId:promotionId, campaignType:promotionType, code:`CAMPAIGN:${{promotionType}}:${{promotionId}}`, title:campaign.name || promotionId, children:page.children}};
        const key = promotionScopeKey(promotionGuideItem);
        promotionState.set(key, {{loading:false, results:page.results, error:'', view:'campaign', campaignKey:'', nextSearchAfter:data.next_search_after || '', sourceTotal:Number(data.source_total || page.results.length), loadingMore:false}});
        renderPromotionGuide();
        document.getElementById('promotionGuideResult')?.scrollIntoView({{behavior:'smooth', block:'start'}});
      }} catch (error) {{
        const target = document.getElementById('promotionGuideResult');
        if (target) target.innerHTML = `<div class="promotion-error">${{safe(error.message)}}</div>`;
      }} finally {{
        button.disabled = false;
        button.innerHTML = originalLabel;
      }}
    }}
    function promotionCampaignPage(data, campaign) {{
      const children = [];
      const results = [];
      (Array.isArray(data.items) ? data.items : []).forEach(entry => {{
          const code = String(entry.item_id || '').toUpperCase();
          if (!/^MLB[0-9]+$/.test(code) || !entry.promotion) return;
          const known = allItems.find(item => String(item.code || '').toUpperCase() === code) || {{}};
          const remote = entry.item && typeof entry.item === 'object' ? entry.item : {{}};
          const campaignMeli = campaign.meli_percentage;
          const campaignSeller = campaign.seller_percentage;
          const row = {{
            ...entry.promotion,
            name:campaign.name || entry.promotion.name || entry.promotion.promotion_type,
            meli_percentage:entry.promotion.meli_percentage ?? campaignMeli,
            seller_percentage:entry.promotion.seller_percentage ?? campaignSeller,
            discount_allocation_source:'campaign_catalog',
          }};
          const currentPrice = Number(known.currentPrice || remote.price || row.original_price || row.price || 0);
          const source = {{...known, code, title:known.title || remote.title || code, currentPrice, thumbnailUrl:known.thumbnailUrl || remote.thumbnail || '', sku:known.sku || remote.seller_sku || '', userProductId:known.userProductId || remote.user_product_id || ''}};
          children.push(source);
          const itemData = {{ok:true, item:{{id:code, title:source.title, price:currentPrice, thumbnail:source.thumbnailUrl, seller_sku:source.sku, user_product_id:source.userProductId}}, promotions:[row], promotion_write_access:data.promotion_write_access || {{allowed:null, status:'unknown'}}}};
          promotionState.set(code, {{...(promotionState.get(code) || {{}}), loading:false, data:itemData, error:''}});
          results.push({{code, data:itemData}});
      }});
      return {{children, results}};
    }}
    async function loadMorePromotionCampaign(button) {{
      if (!promotionGuideItem || promotionGuideItem.detailScope !== 'campaign') return;
      const key = button.dataset.promoScopeKey || promotionScopeKey(promotionGuideItem);
      const state = promotionState.get(key) || {{}};
      if (!state.nextSearchAfter || state.loadingMore) return;
      promotionState.set(key, {{...state, loadingMore:true}});
      renderPromotionGuide();
      try {{
        const campaign = promotionCampaignCatalog.campaigns.find(candidate => String(candidate.promotion_id) === String(promotionGuideItem.campaignId) && String(candidate.promotion_type) === String(promotionGuideItem.campaignType)) || {{name:promotionGuideItem.title}};
        const data = await promotionApiRequest(`/api/promotions/campaign-items?promotion_id=${{encodeURIComponent(promotionGuideItem.campaignId)}}&promotion_type=${{encodeURIComponent(promotionGuideItem.campaignType)}}&search_after=${{encodeURIComponent(state.nextSearchAfter)}}`);
        const page = promotionCampaignPage(data, campaign);
        const existing = new Set((state.results || []).map(result => result.code));
        const newResults = page.results.filter(result => !existing.has(result.code));
        const childCodes = new Set((promotionGuideItem.children || []).map(item => String(item.code || '').toUpperCase()));
        promotionGuideItem.children = [...(promotionGuideItem.children || []), ...page.children.filter(item => !childCodes.has(String(item.code || '').toUpperCase()))];
        promotionState.set(key, {{...state, results:[...(state.results || []), ...newResults], nextSearchAfter:data.next_search_after || '', sourceTotal:Number(data.source_total || state.sourceTotal || 0), loadingMore:false, error:''}});
      }} catch (error) {{
        promotionState.set(key, {{...state, loadingMore:false, error:error.message}});
      }}
      renderPromotionGuide();
    }}
    function renderPromotionGuide() {{
      const target = document.getElementById('promotionGuideResult');
      if (!target || !promotionGuideItem) return;
      const item = promotionGuideItem;
      const state = promotionState.get(item.code) || {{}};
      target.innerHTML = item.detailScope
        ? promotionScopePanelHtml(item)
        : promotionPanelHtml({{...item, currentPrice:state.data?.item?.price || item.currentPrice || 0}});
      activatePromotionPanels();
    }}
    function promotionAuditHtml(entries) {{
      if (!entries.length) return '<p>Nenhuma confirmação registrada nesta conta pelo Dash Ads.</p>';
      return `<div class="scroll-frame"><table><thead><tr><th>Data</th><th>MLB</th><th>Resultado</th><th>Auditoria do agente</th></tr></thead><tbody>${{entries.map(entry => `<tr><td>${{safe(new Date(Number(entry.created_at || 0) * 1000).toLocaleString('pt-BR'))}}</td><td>${{safe(entry.item_id)}}</td><td>${{entry.status === 'success' ? 'Confirmada' : 'Falhou'}}${{entry.idempotent ? ' (repetição segura)' : ''}}</td><td>${{safe(entry.agent_audit_id || 'N/D')}}</td></tr>`).join('')}}</tbody></table></div>`;
    }}
    async function loadPromotionAudit() {{
      const target = document.getElementById('promotionAuditResult');
      target.textContent = 'Carregando histórico...';
      try {{
        const data = await promotionApiRequest('/api/promotions/audit');
        target.innerHTML = promotionAuditHtml(data.entries || []);
      }} catch (error) {{ target.innerHTML = `<p class="promotion-error">${{safe(error.message)}}</p>`; }}
    }}
    function promotionJobLabel(status) {{
      return ({{queued:'Na fila',running:'Processando',completed:'Concluído',completed_with_errors:'Concluído com falhas'}})[String(status || '')] || safe(status || 'Desconhecido');
    }}
    function promotionJobProgressHtml(job, compact = false) {{
      const total = Math.max(0, Number(job.total || 0));
      const completed = Math.max(0, Number(job.completed || 0));
      const percent = total ? Math.min(100, Math.round(completed * 100 / total)) : 0;
      return `<div class="promotion-job-monitor-head"><b>${{promotionJobLabel(job.status)}}</b><span>${{completed}}/${{total}}</span></div><div class="promotion-job-progress"><span style="width:${{percent}}%"></span></div><div class="muted">${{Number(job.succeeded || 0)}} confirmada(s) · ${{Number(job.failed || 0)}} falha(s)${{compact ? '' : ` · lote ${{safe(job.id || '')}}`}}</div>`;
    }}
    function renderPromotionBulkJobs(jobs) {{
      const target = document.getElementById('promotionBulkJobs');
      if (!target) return;
      if (!jobs.length) {{ target.innerHTML = '<span class="muted">Nenhum lote massivo registrado nesta conta.</span>'; return; }}
      target.innerHTML = `<div class="promotion-bulk-summary-head"><b>Processamentos massivos recentes</b><button type="button" data-promo-jobs-refresh>Atualizar</button></div><div class="promotion-bulk-summary-list">${{jobs.map(job => `<div>${{promotionJobProgressHtml(job)}}</div>`).join('')}}</div>`;
      target.querySelector('[data-promo-jobs-refresh]')?.addEventListener('click', loadPromotionBulkJobs);
    }}
    async function loadPromotionBulkJobs() {{
      const target = document.getElementById('promotionBulkJobs');
      try {{
        const data = await promotionApiRequest('/api/promotions/bulk-jobs');
        const jobs = data.jobs || [];
        renderPromotionBulkJobs(jobs);
        const active = jobs.find(job => ['queued','running'].includes(String(job.status || '')));
        if (active) promotionMonitorBulkJob(active.id);
      }} catch (error) {{ if (target) target.innerHTML = `<p class="promotion-error">${{safe(error.message)}}</p>`; }}
    }}
    async function promotionRefreshConfirmedItems(results) {{
      const codes = [...new Set((results || []).filter(result => result.ok).map(result => String(result.item_id || '').toUpperCase()).filter(code => /^MLB\\d+$/.test(code)))];
      for (const code of codes) {{
        try {{
          const data = await promotionApiRequest(`/api/promotions?item_id=${{encodeURIComponent(code)}}`);
          promotionState.set(code, {{...(promotionState.get(code) || {{}}), loading:false, data, error:'', preview:null}});
        }} catch (error) {{}}
      }}
      if (promotionGuideItem) renderPromotionGuide();
    }}
    async function promotionMonitorBulkJob(jobId, scopeKey = '', queued = []) {{
      if (!jobId) return null;
      try {{ localStorage.setItem('promotionBulkJobId', jobId); }} catch (error) {{}}
      if (promotionJobPollTimer) clearTimeout(promotionJobPollTimer);
      const monitor = document.getElementById('promotionJobMonitor');
      if (monitor) {{ monitor.className = 'promotion-job-monitor visible'; monitor.innerHTML = '<b>Consultando processamento massivo...</b>'; }}
      try {{
        const response = await promotionApiRequest(`/api/promotions/bulk-jobs/${{encodeURIComponent(jobId)}}`);
        const job = response.job || {{}};
        if (monitor) {{
          const terminal = ['completed','completed_with_errors'].includes(String(job.status || ''));
          monitor.className = `promotion-job-monitor visible ${{terminal ? (Number(job.failed || 0) ? 'error' : 'done') : ''}}`;
          monitor.innerHTML = promotionJobProgressHtml(job, true);
        }}
        (job.results || []).forEach(result => {{
          const queuedItem = queued.find(row => row.item.selectionKey === result.selection_key);
          if (scopeKey && queuedItem) promotionBulkRunUpdate(scopeKey, queuedItem.item.selectionKey, {{executionStatus:result.ok ? 'success' : 'error', executionError:result.ok ? '' : (result.message || 'Promoção recusada.')}});
        }});
        const terminal = ['completed','completed_with_errors'].includes(String(job.status || ''));
        if (terminal) {{
          try {{ localStorage.removeItem('promotionBulkJobId'); }} catch (error) {{}}
          await promotionRefreshConfirmedItems(job.results || []);
          await loadPromotionBulkJobs();
          return job;
        }}
        promotionJobPollTimer = setTimeout(() => promotionMonitorBulkJob(jobId, scopeKey, queued), 2000);
        return job;
      }} catch (error) {{
        if (monitor) {{ monitor.className = 'promotion-job-monitor visible error'; monitor.innerHTML = `<b>Não foi possível consultar o lote.</b><div class="muted">${{safe(error.message)}}</div>`; }}
        return null;
      }}
    }}
    function promotionAccountEligibleSources() {{
      const costs = financeProfile.costBySku || {{}};
      const profiles = financeProfile.fiscalBySku || {{}};
      const eligibleSkus = new Set(Object.keys(profiles).filter(sku => Number.isFinite(Number(costs[sku])) && Number(costs[sku]) >= 0 && Object.keys(profiles[sku] || {{}}).length));
      const seen = new Set();
      return allItems.filter(item => {{
        const sku = String(item.sku || '').trim();
        const code = String(item.code || '').toUpperCase();
        if (!eligibleSkus.has(sku) || !/^MLB[0-9]+$/.test(code) || seen.has(code)) return false;
        seen.add(code);
        return true;
      }});
    }}
    async function scanPromotionAccount() {{
      const status = document.getElementById('promotionAccountScanStatus');
      const start = document.getElementById('promotionAccountScan');
      const cancel = document.getElementById('promotionAccountScanCancel');
      const sources = promotionAccountEligibleSources();
      if (!sources.length) {{ status.textContent = 'Nenhum anúncio com custo e perfil fiscal salvos foi encontrado.'; return; }}
      promotionAccountScanCancelled = false;
      start.disabled = true;
      cancel.hidden = false;
      const item = {{promotionGuide:true, detailScope:'account', detailId:'fiscal-ready', code:'ACCOUNT:FISCAL-READY', title:'Conta inteira', children:sources}};
      const key = promotionScopeKey(item);
      promotionGuideItem = item;
      promotionState.set(key, {{loading:true, results:null, error:'', selectedListingKeys:[]}});
      renderPromotionGuide();
      const results = [];
      const pending = sources.map(source => String(source.code || '').toUpperCase());
      let completed = 0;
      status.textContent = `0 de ${{pending.length}} anúncios consultados.`;
      const worker = async () => {{
        while (pending.length && !promotionAccountScanCancelled) {{
          const code = pending.shift();
          try {{
            const data = await promotionApiRequest(`/api/promotions?item_id=${{encodeURIComponent(code)}}`);
            promotionState.set(code, {{...(promotionState.get(code) || {{}}), loading:false, data, error:''}});
            results.push({{code, data}});
          }} catch (error) {{ results.push({{code, error:error.message}}); }}
          completed += 1;
          status.textContent = `${{completed}} de ${{sources.length}} anúncios consultados${{promotionAccountScanCancelled ? ' · interrompido' : ''}}.`;
          if (completed % 20 === 0) await new Promise(resolve => setTimeout(resolve, 350));
        }}
      }};
      await Promise.all(Array.from({{length:Math.min(3, pending.length)}}, worker));
      results.sort((a, b) => a.code.localeCompare(b.code, 'pt-BR'));
      promotionState.set(key, {{loading:false, results, error:promotionAccountScanCancelled ? 'Consulta interrompida; somente os anúncios concluídos são exibidos.' : '', selectedListingKeys:[]}});
      status.textContent = `${{results.filter(result => result.data).length}} anúncio(s) consultado(s), ${{results.filter(result => result.error).length}} falha(s). Revise os candidatos abaixo.`;
      start.disabled = false;
      cancel.hidden = true;
      renderPromotionGuide();
    }}
    async function promotionRunCollectivePreview(scopeKey, jobs, campaignName, operation = 'join') {{
      if (!jobs.length) return;
      const runItems = jobs.map(job => {{
        const financial = promotionFinancialResult(job.row, job.source);
        return {{selectionKey:job.selectionKey, code:job.code, title:job.title, sku:job.source.sku || '', action:operation,
          price:promotionEffectivePrice(job.row, job.source), profit:financial.available ? financial.profit : null,
          margin:financial.available ? financial.margin : null, status:'pending', error:''}};
      }});
      promotionStateUpdate(scopeKey, {{bulkRun:{{groupKey:'collective', campaignName, operation, items:runItems, approvedSelectionKeys:[], confirmation:null}}}});
      const pending = [...jobs];
      const worker = async () => {{
        while (pending.length) {{
          const job = pending.shift();
          const row = job.row || {{}};
          const active = ['started','active'].includes(String(row.status || '').toLowerCase());
          const allowed = (operation === 'join' && row.can_join === true && !active)
            || (operation === 'update' && row.can_update === true && active)
            || (operation === 'remove' && row.can_leave === true && active);
          if (!allowed) {{
            const error = `A ação selecionada (${{operation === 'join' ? 'Participar' : operation === 'update' ? 'Alterar' : 'Sair'}}) não está disponível para este anúncio.`;
            promotionStateUpdate(job.code, {{loading:false, preview:null, error}});
            promotionBulkRunUpdate(scopeKey, job.selectionKey, {{status:'error', error}});
            continue;
          }}
          const body = {{item_id:job.code, action:operation, promotion_type:row.promotion_type, promotion_id:row.promotion_id, offer_id:row.offer_id}};
          if (operation !== 'remove' && row.action_mode !== 'join_fixed_offer') body.deal_price = promotionEffectivePrice(row, job.source);
          promotionStateUpdate(job.code, {{loading:true, error:'', preview:null, result:null}});
          try {{
            const preview = await promotionApiRequest('/api/promotions/preview', 'POST', body);
            promotionStateUpdate(job.code, {{loading:false, preview, error:''}});
            promotionBulkRunUpdate(scopeKey, job.selectionKey, {{status:'ready', error:''}});
          }} catch (error) {{
            promotionStateUpdate(job.code, {{loading:false, preview:null, error:error.message}});
            promotionBulkRunUpdate(scopeKey, job.selectionKey, {{status:'error', error:error.message}});
          }}
        }}
      }};
      await Promise.all(Array.from({{length:Math.min(3, pending.length)}}, worker));
    }}
    async function promotionRequoteEditedPrice(input) {{
      const code = input.dataset.promoItem;
      const index = Number(input.dataset.promoCampaignPrice);
      const action = input.dataset.promoOperation || 'join';
      const price = Number(input.value || 0);
      if (!input.checkValidity() || !Number.isFinite(price) || price <= 0) {{ input.reportValidity(); return; }}
      const state = promotionState.get(code) || {{}};
      const rows = [...(state.data?.promotions || [])];
      const row = rows[index];
      if (!row) return;
      rows[index] = {{...row, preview_price:price,
        receipt_quote:{{available:false, reason:'Atualizando tarifa, frete e recebimento para o preço informado...'}}}};
      const data = {{...(state.data || {{}}), promotions:rows}};
      const body = {{item_id:code, action, promotion_type:row.promotion_type, promotion_id:row.promotion_id, offer_id:row.offer_id, deal_price:price}};
      if (action === 'create') Object.assign(body, promotionDraftPeriod(code, index));
      promotionStateUpdate(code, {{loading:true, data, error:'', preview:null, result:null}}, index);
      try {{
        const preview = await promotionApiRequest('/api/promotions/preview', 'POST', body);
        const latest = promotionState.get(code) || {{}};
        const updatedRows = [...(latest.data?.promotions || [])];
        const updated = updatedRows[index] || row;
        updatedRows[index] = {{...updated, preview_price:price,
          receipt_quote:preview.summary?.receipt_quote || {{available:false, reason:'O Mercado Livre não retornou a cotação deste preço.'}},
          flex_receipt_quote:preview.summary?.flex_receipt_quote || updated.flex_receipt_quote}};
        promotionStateUpdate(code, {{loading:false, data:{{...(latest.data || {{}}), promotions:updatedRows}}, preview, error:''}}, index);
      }} catch (error) {{
        const latest = promotionState.get(code) || {{}};
        const updatedRows = [...(latest.data?.promotions || [])];
        updatedRows[index] = {{...(updatedRows[index] || row), preview_price:price,
          receipt_quote:{{available:false, reason:error.message}}}};
        promotionStateUpdate(code, {{loading:false, data:{{...(latest.data || {{}}), promotions:updatedRows}}, preview:null, error:error.message}}, index);
      }}
    }}
    async function promotionPreviewAtPrice(code, row, action, price, item, index) {{
      const body = {{item_id:code, action, promotion_type:row.promotion_type, promotion_id:row.promotion_id, offer_id:row.offer_id, deal_price:price}};
      if (action === 'create') Object.assign(body, promotionDraftPeriod(code, index));
      const preview = await promotionApiRequest('/api/promotions/preview', 'POST', body);
      const quotedRow = {{...row, preview_price:price,
        receipt_quote:preview.summary?.receipt_quote || {{available:false, reason:'O Mercado Livre não retornou a cotação deste preço.'}},
        flex_receipt_quote:preview.summary?.flex_receipt_quote || row.flex_receipt_quote}};
      return {{preview, quotedRow, financial:promotionSimulationFinancialResult(quotedRow, item)}};
    }}
    async function promotionRequoteTargetMargin(input) {{
      const code = input.dataset.promoItem;
      const index = Number(input.dataset.promoTargetMargin);
      const action = input.dataset.promoOperation || 'join';
      const target = Number(input.value);
      const feedback = input.closest('.promotion-price-editor')?.querySelector(`[data-promo-target-feedback="${{index}}"]`);
      if (!input.checkValidity() || !Number.isFinite(target)) {{ input.reportValidity(); return; }}
      const state = promotionState.get(code) || {{}};
      const rows = [...(state.data?.promotions || [])];
      const row = rows[index];
      if (!row) return;
      // This field is a simulator, not a write action. Keep the user's target
      // in live state before any async quote so a rejected boundary probe does
      // not redraw the row with the old calculated margin.
      rows[index] = {{...row, target_margin:target}};
      const dataWithTarget = {{...(state.data || {{}}), promotions:rows}};
      const apiItem = state.data?.item || {{}};
      const guideItem = (promotionGuideItem?.children || []).find(candidate =>
        String(candidate.code || '').toUpperCase() === String(code || '').toUpperCase()) || {{}};
      // The row is rendered with the guide child, which carries the normalized
      // SKU used by financeProfile. The promotions endpoint may omit seller_sku;
      // preserve both sources so the solver uses the same saved cost as the row.
      const item = {{...guideItem, ...apiItem, code,
        sku:apiItem.seller_sku || apiItem.sku || guideItem.sku || '',
        currentPrice:apiItem.price || guideItem.currentPrice || row.original_price || 0}};
      const minimum = Number(row.min_discounted_price);
      const maximum = Number(row.max_discounted_price);
      const originalPrice = Number(row.original_price || item.currentPrice || 0);
      const effectivePrice = Number(promotionEffectivePrice(row, item));
      // When the opportunity omits explicit limits, never probe R$ 0,01. That
      // invalid endpoint can leave the upstream preview waiting indefinitely.
      // Start from the already quoted price and expand only toward the target.
      const floor = Number.isFinite(minimum) && minimum > 0 ? minimum : Math.max(0.01, originalPrice * 0.2);
      let ceiling = Number.isFinite(maximum) && maximum > 0 ? maximum : originalPrice;
      // Mercado Livre rejects a promotional price equal to the current item
      // price. The old solver tested that invalid endpoint, received HTTP 400
      // and then erased the simulation fields during the error re-render.
      if (Number.isFinite(originalPrice) && originalPrice > 0) ceiling = Math.min(ceiling, Math.floor((originalPrice - 0.01) * 100) / 100);
      if (!(ceiling >= floor) || !(effectivePrice >= floor && effectivePrice <= ceiling)) {{
        if (feedback) {{ feedback.textContent = 'O Mercado Livre não informou uma faixa de preço válida para esta oportunidade.'; feedback.classList.add('error'); }}
        return;
      }}
      input.disabled = true;
      if (feedback) {{ feedback.textContent = 'Calculando o preço para a margem desejada…'; feedback.classList.remove('error'); }}
      promotionStateUpdate(code, {{loading:true, data:dataWithTarget, error:'', preview:null, result:null}});
      try {{
        const evaluated = new Map();
        const evaluate = async value => {{
          const price = Math.round(Math.max(floor, Math.min(ceiling, value)) * 100) / 100;
          const key = price.toFixed(2);
          if (!evaluated.has(key)) evaluated.set(key, await promotionPreviewAtPrice(code, row, action, price, item, index));
          return {{price, ...evaluated.get(key)}};
        }};
        const currentFinancial = promotionSimulationFinancialResult(row, item);
        if (!currentFinancial.available) throw new Error('Custo ou cotação insuficientes para calcular o preço pela margem.');
        const current = {{price:effectivePrice, preview:null, quotedRow:row, financial:currentFinancial}};
        evaluated.set(effectivePrice.toFixed(2), current);
        let lower = current;
        let upper = current;
        if (target < currentFinancial.margin - 0.01) {{
          for (let attempt = 0; attempt < 6 && lower.price > floor + 0.009; attempt += 1) {{
            upper = lower;
            lower = await evaluate(Math.max(floor, lower.price * 0.9));
            if (!lower.financial.available) throw new Error('O Mercado Livre não retornou cotação completa durante o cálculo da margem.');
            if (lower.financial.margin <= target + 0.01) break;
          }}
        }} else if (target > currentFinancial.margin + 0.01) {{
          for (let attempt = 0; attempt < 6 && upper.price < ceiling - 0.009; attempt += 1) {{
            lower = upper;
            upper = await evaluate(Math.min(ceiling, upper.price * 1.1));
            if (!upper.financial.available) throw new Error('O Mercado Livre não retornou cotação completa durante o cálculo da margem.');
            if (upper.financial.margin >= target - 0.01) break;
          }}
        }}
        if (lower.financial.margin > upper.financial.margin) throw new Error('A margem não evoluiu de forma previsível dentro da faixa permitida; ajuste o preço manualmente.');
        const minMargin = Math.min(lower.financial.margin, upper.financial.margin);
        const maxMargin = Math.max(lower.financial.margin, upper.financial.margin);
        if (target < minMargin - 0.01 || target > maxMargin + 0.01) {{
          throw new Error(`Margem de ${{target.toLocaleString('pt-BR')}}% fora da faixa permitida. Nesta promoção, a margem calculável vai de ${{minMargin.toLocaleString('pt-BR',{{minimumFractionDigits:2,maximumFractionDigits:2}})}}% a ${{maxMargin.toLocaleString('pt-BR',{{minimumFractionDigits:2,maximumFractionDigits:2}})}}%.`);
        }}
        let best = Math.abs(lower.financial.margin - target) <= Math.abs(upper.financial.margin - target) ? lower : upper;
        let low = lower.price;
        let high = upper.price;
        for (let attempt = 0; attempt < 6 && high - low > 0.01; attempt += 1) {{
          const marginSpan = upper.financial.margin - lower.financial.margin;
          const interpolated = marginSpan > 0.0001
            ? lower.price + (target - lower.financial.margin) * (upper.price - lower.price) / marginSpan
            : (low + high) / 2;
          const middle = await evaluate(interpolated <= low || interpolated >= high ? (low + high) / 2 : interpolated);
          if (!middle.financial.available) throw new Error('O Mercado Livre não retornou cotação completa durante o cálculo da margem.');
          if (Math.abs(middle.financial.margin - target) < Math.abs(best.financial.margin - target)) best = middle;
          if (Math.abs(middle.financial.margin - target) <= 0.02) break;
          if (middle.financial.margin < target) {{ low = middle.price + 0.01; lower = middle; }}
          else {{ high = middle.price - 0.01; upper = middle; }}
        }}
        const latest = promotionState.get(code) || {{}};
        const updatedRows = [...(latest.data?.promotions || [])];
        updatedRows[index] = {{...(updatedRows[index] || row), ...best.quotedRow, target_margin:target}};
        promotionStateUpdate(code, {{loading:false, data:{{...(latest.data || {{}}), promotions:updatedRows}}, preview:best.preview, error:''}});
      }} catch (error) {{
        const latest = promotionState.get(code) || {{}};
        const updatedRows = [...(latest.data?.promotions || [])];
        updatedRows[index] = {{...(updatedRows[index] || row), target_margin:target}};
        promotionStateUpdate(code, {{loading:false, data:{{...(latest.data || {{}}), promotions:updatedRows}}, preview:null, error:`Simulação não concluída: ${{error.message}}`}});
      }}
    }}
    function activatePromotionPanels() {{
      document.querySelectorAll('[data-promo-config-open]').forEach(button => button.addEventListener('click', () => {{
        const dialog = button.parentElement.querySelector('dialog');
        const action = dialog?.querySelector('[data-promo-campaign]');
        activePromotionConfigKey = action ? `${{action.dataset.promoItem}}:${{action.dataset.promoCampaign}}` : '';
        dialog?.showModal();
      }}));
      document.querySelectorAll('[data-promo-config-close]').forEach(button => button.addEventListener('click', () => {{ activePromotionConfigKey = ''; button.closest('dialog')?.close(); }}));
      // Promotion rows are replaced whenever one of their async reads finishes.
      // Bind the simulators once on the stable guide container so newly rendered
      // price/margin inputs keep working without duplicate API requests.
      const promotionGuide = document.getElementById('promotionGuideResult');
      if (promotionGuide && promotionGuide.dataset.promoSimulationBound !== 'true') {{
        promotionGuide.dataset.promoSimulationBound = 'true';
        promotionGuide.addEventListener('click', event => {{
          const button = event.target.closest?.('[data-promo-use-active-price]');
          if (!button || !promotionGuide.contains(button)) return;
          const input = [...promotionGuide.querySelectorAll('[data-promo-campaign-price]')].find(candidate => candidate.dataset.promoItem === button.dataset.promoItem && candidate.dataset.promoCampaignPrice === button.dataset.promoUseActivePrice);
          if (!input) return;
          input.value = button.dataset.promoActivePrice;
          promotionRequoteEditedPrice(input);
        }});
        promotionGuide.addEventListener('focusout', event => {{
          const input = event.target.closest?.('[data-promo-campaign-price]');
          if (!input || !promotionGuide.contains(input)) return;
          promotionRequoteEditedPrice(input);
        }});
        promotionGuide.addEventListener('change', event => {{
          const dateInput = event.target.closest?.('[data-promo-row-start], [data-promo-row-finish]');
          if (dateInput && promotionGuide.contains(dateInput)) {{
            const key = `${{dateInput.dataset.promoItem}}:${{dateInput.dataset.promoIndex}}`;
            const draft = promotionDateDrafts.get(key) || {{}};
            promotionDateDrafts.set(key, {{...draft, [dateInput.hasAttribute('data-promo-row-start') ? 'start' : 'finish']:dateInput.value}});
          }}
          const input = event.target.closest?.('[data-promo-target-margin]');
          if (input && promotionGuide.contains(input)) promotionRequoteTargetMargin(input);
        }});
      }}
      document.querySelectorAll('[data-promo-scope-view]').forEach(button => button.addEventListener('click', () => {{
        promotionStateUpdate(button.dataset.promoScopeKey, {{view:button.dataset.promoScopeView}});
      }}));
      document.querySelectorAll('[data-promo-scope-search]').forEach(input => input.addEventListener('input', () => {{
        promotionStateUpdate(input.dataset.promoScopeKey, {{scopeSearch:input.value || ''}});
      }}));
      document.querySelectorAll('[data-promo-campaign-filter]').forEach(button => button.addEventListener('click', () => {{
        promotionStateUpdate(button.dataset.promoScopeKey, {{campaignKey:button.dataset.promoCampaignFilter || '', view:'campaign'}});
      }}));
      document.querySelectorAll('[data-promo-campaign-more]').forEach(button => button.addEventListener('click', () => loadMorePromotionCampaign(button)));
      document.querySelectorAll('[data-promo-bulk-select]').forEach(input => input.addEventListener('change', () => {{
        const state = promotionState.get(input.dataset.promoScopeKey) || {{}};
        const selected = new Set(state.selectedListingKeys || []);
        if (input.checked) selected.add(input.dataset.promoBulkSelect); else selected.delete(input.dataset.promoBulkSelect);
        promotionStateUpdate(input.dataset.promoScopeKey, {{selectedListingKeys:[...selected]}});
      }}));
      document.querySelectorAll('[data-promo-bulk-all]').forEach(input => input.addEventListener('change', () => {{
        const key = input.dataset.promoScopeKey;
        const state = promotionState.get(key) || {{}};
        const selected = new Set(state.selectedListingKeys || []);
        const visibleResults = (state.results || []).filter(result => promotionMatchesScopeSearch(result, state.scopeSearch));
        const group = promotionCampaignGroups(visibleResults).find(candidate => candidate.key === input.dataset.promoBulkAll);
        (group?.listings || []).forEach(listing => {{
          const selectionKey = `${{group.key}}|${{listing.code}}|${{listing.index}}`;
          if (input.checked) selected.add(selectionKey); else selected.delete(selectionKey);
        }});
        promotionStateUpdate(key, {{selectedListingKeys:[...selected]}});
      }}));
      document.querySelectorAll('[data-promo-bulk-all-visible]').forEach(input => input.addEventListener('change', () => {{
        const key = input.dataset.promoScopeKey;
        const state = promotionState.get(key) || {{}};
        const selected = new Set(state.selectedListingKeys || []);
        promotionVisibleListings(state).forEach(listing => {{
          if (input.checked) selected.add(listing.selectionKey); else selected.delete(listing.selectionKey);
        }});
        promotionStateUpdate(key, {{selectedListingKeys:[...selected]}});
      }}));
      document.querySelectorAll('[data-promo-recommend]').forEach(button => button.addEventListener('click', () => {{
        const key = button.dataset.promoScopeKey;
        const state = promotionState.get(key) || {{}};
        const sources = promotionGuideItem ? promotionScopeItems(promotionGuideItem) : [];
        const recommendation = promotionMarginRecommendations(state.results || [], sources, promotionMarginTarget, String(state.campaignKey || ''), String(state.scopeSearch || ''));
        promotionStateUpdate(key, {{selectedListingKeys:recommendation.recommended.map(item => item.selectionKey)}});
      }}));
      document.querySelectorAll('[data-promo-recommend-preview]').forEach(button => button.addEventListener('click', async () => {{
        const key = button.dataset.promoScopeKey;
        const state = promotionState.get(key) || {{}};
        const sources = promotionGuideItem ? promotionScopeItems(promotionGuideItem) : [];
        const sourceByCode = new Map(sources.map(source => [String(source.code || '').toUpperCase(), source]));
        const recommendation = promotionMarginRecommendations(state.results || [], sources, promotionMarginTarget, String(state.campaignKey || ''), String(state.scopeSearch || ''));
        const selected = new Set(state.selectedListingKeys || []);
        const listingByKey = new Map();
        promotionCampaignGroups((state.results || []).filter(result => promotionMatchesScopeSearch(result, state.scopeSearch))).forEach(group => group.listings.forEach(listing => {{
          const selectionKey = `${{group.key}}|${{listing.code}}|${{listing.index}}`;
          listingByKey.set(selectionKey, {{...listing, selectionKey, campaignName:group.name}});
        }}));
        const jobs = recommendation.recommended.filter(item => selected.has(item.selectionKey)).map(item => {{
          const listing = listingByKey.get(item.selectionKey);
          return listing ? {{...listing, source:sourceByCode.get(listing.code) || {{}}}} : null;
        }}).filter(Boolean);
        button.disabled = true;
        await promotionRunCollectivePreview(key, jobs, 'Recomendações por margem', 'join');
      }}));
      document.querySelectorAll('[data-promo-bulk-preview]').forEach(button => button.addEventListener('click', async () => {{
        const key = button.dataset.promoScopeKey;
        const state = promotionState.get(key) || {{}};
        const group = promotionCampaignGroups(state.results || []).find(candidate => candidate.key === button.dataset.promoBulkPreview);
        const selected = new Set(state.selectedListingKeys || []);
        const operation = button.closest('[data-promo-bulk-group]')?.querySelector('[data-promo-bulk-operation]')?.value || 'join';
        const jobs = (group?.listings || []).filter(listing => selected.has(`${{group.key}}|${{listing.code}}|${{listing.index}}`));
        if (!jobs.length) return;
        const sources = promotionGuideItem ? promotionScopeItems(promotionGuideItem) : [];
        const previewJobs = jobs.map(listing => {{
          const source = sources.find(candidate => String(candidate.code || '').toUpperCase() === listing.code) || {{}};
          const row = (promotionState.get(listing.code)?.data?.promotions || [])[listing.index] || listing.row || {{}};
          return {{...listing, row, source, selectionKey:`${{group.key}}|${{listing.code}}|${{listing.index}}`}};
        }});
        button.disabled = true;
        await promotionRunCollectivePreview(key, previewJobs, group.name, operation);
      }}));
      document.querySelectorAll('[data-promo-bulk-preview-visible]').forEach(button => button.addEventListener('click', async () => {{
        const key = button.dataset.promoScopeKey;
        const state = promotionState.get(key) || {{}};
        const selected = new Set(state.selectedListingKeys || []);
        const operation = button.closest('[data-promo-bulk-group]')?.querySelector('[data-promo-bulk-operation]')?.value || 'join';
        const sources = promotionGuideItem ? promotionScopeItems(promotionGuideItem) : [];
        const jobs = promotionVisibleListings(state).filter(listing => selected.has(listing.selectionKey)).map(listing => {{
          const source = sources.find(candidate => String(candidate.code || '').toUpperCase() === listing.code) || {{}};
          const row = (promotionState.get(listing.code)?.data?.promotions || []).find(candidate => promotionSameOpportunity(candidate, listing.row)) || listing.row || {{}};
          return {{...listing, row, source}};
        }});
        if (!jobs.length) return;
        const viewLabel = {{campaign:'Campanha', sku:'SKU', hybrid:'Híbrida', listing:'Anúncio/variação'}}[state.view || 'hybrid'];
        button.disabled = true;
        await promotionRunCollectivePreview(key, jobs, `${{viewLabel}} · itens visíveis`, operation);
      }}));
      document.querySelectorAll('[data-promo-bulk-approve]').forEach(input => input.addEventListener('change', () => {{
        const key = input.dataset.promoScopeKey;
        const state = promotionState.get(key) || {{}};
        const bulkRun = state.bulkRun || {{items:[]}};
        const approved = new Set(bulkRun.approvedSelectionKeys || []);
        if (input.checked) approved.add(input.dataset.promoBulkApprove); else approved.delete(input.dataset.promoBulkApprove);
        promotionStateUpdate(key, {{bulkRun:{{...bulkRun, approvedSelectionKeys:[...approved], confirmation:null}}}});
      }}));
      document.querySelectorAll('[data-promo-bulk-approve-all]').forEach(input => input.addEventListener('change', () => {{
        const key = input.dataset.promoScopeKey;
        const state = promotionState.get(key) || {{}};
        const bulkRun = state.bulkRun || {{items:[]}};
        const readyKeys = (bulkRun.items || []).filter(item => item.status === 'ready').map(item => item.selectionKey);
        promotionStateUpdate(key, {{bulkRun:{{...bulkRun, approvedSelectionKeys:input.checked ? readyKeys : [], confirmation:null}}}});
      }}));
      document.querySelectorAll('[data-promo-bulk-stage-confirm]').forEach(button => button.addEventListener('click', () => {{
        const key = button.dataset.promoScopeKey;
        const state = promotionState.get(key) || {{}};
        const bulkRun = state.bulkRun || {{items:[]}};
        const readyKeys = new Set((bulkRun.items || []).filter(item => item.status === 'ready').map(item => item.selectionKey));
        const selectionKeys = (bulkRun.approvedSelectionKeys || []).filter(selectionKey => readyKeys.has(selectionKey));
        if (!selectionKeys.length) return;
        promotionStateUpdate(key, {{bulkRun:{{...bulkRun, approvedSelectionKeys:selectionKeys, confirmation:{{selectionKeys, confirmedAt:Date.now()}}, executionAcknowledged:false}}}});
      }}));
      document.querySelectorAll('[data-promo-bulk-execution-ack]').forEach(input => input.addEventListener('change', () => {{
        const key = input.dataset.promoScopeKey;
        const state = promotionState.get(key) || {{}};
        const bulkRun = state.bulkRun || {{items:[]}};
        promotionStateUpdate(key, {{bulkRun:{{...bulkRun, executionAcknowledged:input.checked}}}});
      }}));
      document.querySelectorAll('[data-promo-bulk-execute]').forEach(button => button.addEventListener('click', async () => {{
        const key = button.dataset.promoScopeKey;
        const state = promotionState.get(key) || {{}};
        const bulkRun = state.bulkRun || {{items:[]}};
        if (!bulkRun.executionAcknowledged || !bulkRun.confirmation?.selectionKeys?.length) return;
        const stagedKeys = new Set(bulkRun.confirmation.selectionKeys);
        const hasFailures = (bulkRun.items || []).some(item => stagedKeys.has(item.selectionKey) && item.executionStatus === 'error');
        const candidates = (bulkRun.items || []).filter(item => stagedKeys.has(item.selectionKey) && (hasFailures ? item.executionStatus === 'error' : !['success','pending'].includes(item.executionStatus)));
        button.disabled = true;
        promotionStateUpdate(key, {{bulkRun:{{...bulkRun, executionAcknowledged:false}}}});
        const queued = [];
        for (const item of candidates) {{
          const previewToken = promotionState.get(item.code)?.preview?.preview_token;
          if (!previewToken) {{
            promotionBulkRunUpdate(key, item.selectionKey, {{executionStatus:'error', executionError:'Prévia ausente ou expirada. Gere uma nova prévia antes de executar.'}});
            continue;
          }}
          queued.push({{item, item_id:item.code, preview_token:previewToken}});
          promotionBulkRunUpdate(key, item.selectionKey, {{executionStatus:'running', executionAttempt:1, executionError:'Lote enviado ao processamento em segundo plano.'}});
        }}
        if (queued.length) {{
          try {{
            const created = await promotionApiRequest('/api/promotions/bulk-jobs', 'POST', {{items:queued.map(row => ({{item_id:row.item_id, preview_token:row.preview_token, selection_key:row.item.selectionKey}}))}});
            const jobId = created.job?.id;
            if (!jobId) throw new Error('O servidor não retornou a identificação do lote.');
            await promotionMonitorBulkJob(jobId, key, queued);
          }} catch (error) {{
            queued.forEach(row => promotionBulkRunUpdate(key, row.item.selectionKey, {{executionStatus:'error', executionError:`Falha ao iniciar ou consultar o lote: ${{error.message}}`}}));
          }}
        }}
        loadPromotionAudit();
      }}));
      document.querySelectorAll('[data-promo-load]').forEach(button => button.addEventListener('click', async () => {{
        const code = button.dataset.promoLoad;
        promotionStateUpdate(code, {{loading:true, error:'', preview:null, result:null}});
        try {{
          await loadFinanceProfile();
          const data = await promotionApiRequest(`/api/promotions?item_id=${{encodeURIComponent(code)}}`);
          promotionStateUpdate(code, {{loading:false, data, error:''}});
        }} catch (error) {{ promotionStateUpdate(code, {{loading:false, error:error.message}}); }}
      }}));
      document.querySelectorAll('[data-promo-load-scope]').forEach(button => button.addEventListener('click', async () => {{
        const key = button.dataset.promoLoadScope;
        const codes = [...new Set(String(button.dataset.promoScopeCodes || '').split(',').map(code => code.trim().toUpperCase()).filter(code => /^MLB\\d+$/.test(code)))];
        if (!codes.length) {{ promotionStateUpdate(key, {{loading:false, results:[], error:'Nenhum MLB individual foi encontrado neste grupo.'}}); return; }}
        promotionStateUpdate(key, {{loading:true, results:null, error:''}});
        await loadFinanceProfile();
        const pending = [...codes];
        const results = [];
        const worker = async () => {{
          while (pending.length) {{
            const code = pending.shift();
            try {{ const data = await promotionApiRequest(`/api/promotions?item_id=${{encodeURIComponent(code)}}`); promotionStateUpdate(code, {{loading:false, data, error:''}}); results.push({{code, data}}); }}
            catch (error) {{ results.push({{code, error:error.message}}); }}
          }}
        }};
        await Promise.all(Array.from({{length:Math.min(3, pending.length)}}, worker));
        results.sort((a, b) => a.code.localeCompare(b.code, 'pt-BR'));
        promotionStateUpdate(key, {{loading:false, results, error:''}});
      }}));
      document.querySelectorAll('[data-promo-direct]').forEach(button => button.addEventListener('click', async () => {{
        const code = button.dataset.promoItem;
        const state = promotionState.get(code) || {{}};
        const index = Number(button.dataset.promoDirect);
        const row = (state.data?.promotions || [])[index];
        if (!row) {{
          promotionStateUpdate(code, {{loading:false, error:'A oportunidade foi atualizada ou expirou. Consulte as promoções novamente antes de tentar a ação.', preview:null, result:null}});
          return;
        }}
        const action = button.dataset.promoOperation || 'join';
        const rowRoot = button.closest('tr');
        const editedPrice = Number(rowRoot?.querySelector(`[data-promo-campaign-price="${{index}}"]`)?.value || promotionEffectivePrice(row));
        const body = {{item_id:code, action, promotion_type:row.promotion_type, promotion_id:row.promotion_id, offer_id:row.offer_id}};
        if (action === 'create' || (action !== 'remove' && row.action_mode !== 'join_fixed_offer')) body.deal_price = editedPrice;
        if (action === 'create') {{
          body.start_date = rowRoot?.querySelector('[data-promo-row-start]')?.value;
          body.finish_date = rowRoot?.querySelector('[data-promo-row-finish]')?.value;
        }}
        activePromotionConfigKey = action === 'create' ? '' : `${{code}}:${{index}}`;
        promotionStateUpdate(code, {{loading:true, error:'', preview:null, result:null}});
        try {{
          const preview = await promotionApiRequest('/api/promotions/preview', 'POST', body);
          promotionStateUpdate(code, {{loading:false, preview, result:null, error:''}});
        }} catch (error) {{ promotionStateUpdate(code, {{loading:false, error:error.message}}); }}
      }}));
      document.querySelectorAll('[data-promo-campaign]').forEach(button => button.addEventListener('click', async () => {{
        const code = button.dataset.promoItem;
        const state = promotionState.get(code) || {{}};
        const index = Number(button.dataset.promoCampaign);
        const row = (state.data?.promotions || [])[index];
        if (!row) {{ promotionStateUpdate(code, {{loading:false, error:'A oportunidade foi atualizada ou expirou. Consulte as promoções novamente antes de tentar a ação.', preview:null, result:null}}); return; }}
        const action = button.dataset.promoOperation || 'join';
        const price = Number(button.closest('dialog')?.querySelector(`[data-promo-campaign-price="${{index}}"]`)?.value || document.querySelector(`[data-promotion-item="${{code}}"] [data-promo-campaign-price="${{index}}"]`)?.value || 0);
        const body = {{item_id:code, action, promotion_type:row.promotion_type, promotion_id:row.promotion_id, offer_id:row.offer_id}};
        if (action !== 'remove' && row.action_mode !== 'join_fixed_offer') body.deal_price = price;
        activePromotionConfigKey = `${{code}}:${{index}}`;
        promotionStateUpdate(code, {{loading:true, error:'', preview:null, result:null}});
        try {{
          const preview = await promotionApiRequest('/api/promotions/preview', 'POST', body);
          promotionStateUpdate(code, {{loading:false, preview, result:null, error:''}});
        }} catch (error) {{ promotionStateUpdate(code, {{loading:false, error:error.message}}); }}
      }}));
      document.querySelectorAll('[data-promo-create-campaign]').forEach(button => button.addEventListener('click', async () => {{
        const code = button.dataset.promoCreateCampaign;
        const root = document.querySelector(`[data-promotion-item="${{code}}"]`);
        const body = {{item_id:code, action:'create_campaign', promotion_type:'SELLER_CAMPAIGN', name:root.querySelector('[data-promo-campaign-name]').value, start_date:root.querySelector('[data-promo-campaign-start]').value, finish_date:root.querySelector('[data-promo-campaign-finish]').value}};
        promotionStateUpdate(code, {{loading:true, error:'', preview:null, result:null}});
        try {{ const preview = await promotionApiRequest('/api/promotions/preview', 'POST', body); promotionStateUpdate(code, {{loading:false, preview, error:''}}); }}
        catch (error) {{ promotionStateUpdate(code, {{loading:false, error:error.message}}); }}
      }}));
      document.querySelectorAll('[data-promo-custom]').forEach(button => button.addEventListener('click', async () => {{
        const code = button.dataset.promoCustom;
        const root = document.querySelector(`[data-promotion-item="${{code}}"]`);
        const body = {{item_id:code, promotion_type:'PRICE_DISCOUNT', deal_price:Number(root.querySelector('[data-promo-custom-price]').value || 0), start_date:root.querySelector('[data-promo-start]').value, finish_date:root.querySelector('[data-promo-finish]').value}};
        promotionStateUpdate(code, {{loading:true, error:'', preview:null, result:null}});
        try {{
          const preview = await promotionApiRequest('/api/promotions/preview', 'POST', body);
          promotionStateUpdate(code, {{loading:false, preview, error:''}});
        }} catch (error) {{ promotionStateUpdate(code, {{loading:false, error:error.message}}); }}
      }}));
      document.querySelectorAll('[data-promo-confirm]').forEach(button => button.addEventListener('click', async () => {{
        const code = button.dataset.promoConfirm;
        const state = promotionState.get(code) || {{}};
        if (!state.preview?.preview_token) return;
        const preview = state.preview;
        promotionStateUpdate(code, {{loading:true, confirmation:{{status:'processing', attempt:1, maxAttempts:30}}, error:'', result:null}});
        try {{
          const result = await promotionApiRequest('/api/promotions/confirm', 'POST', {{item_id:code, preview_token:preview.preview_token}});
          await pollPromotionConfirmation(code, preview, result);
        }} catch (error) {{
          if (['promotion_confirmation_unverified','promotion_removal_unverified','campaign_confirmation_unverified','confirmation_in_progress','confirmation_state_unknown'].includes(String(error.code || ''))) {{
            await pollPromotionConfirmation(code, preview);
          }} else {{
            promotionStateUpdate(code, {{loading:false, confirmation:{{status:'rejected', reason:error.message}}, error:`Promoção recusada: ${{error.message}}`}});
          }}
        }}
      }}));
    }}
    function pricingPreviewBlock(item) {{
      const change = Number(item.priceChangePct || 0);
      const hasSignal = item.pricingSignal === 'indicio_alta_preco_com_interrupcao' && Number(item.suggestedTestPrice || 0) > 0;
      const analysis = hasSignal
        ? `O preco observado esta ${{(change * 100).toLocaleString('pt-BR', {{minimumFractionDigits:1, maximumFractionDigits:1}})}}% acima da ultima venda. Isso e um indicio, nao prova de causalidade.`
        : 'Ainda nao ha evidencia suficiente no cache para atribuir a variacao de vendas ao preco.';
      const suggestion = hasSignal
        ? `Teste sugerido: ${{brl(item.suggestedTestPrice)}}. O valor preserva 60% do aumento observado e deve ser validado com margem, tarifa e frete.`
        : 'Nenhum preco de teste foi calculado.';
      const exactMlb = /^MLB\\d+$/.test(String(item.code || '').toUpperCase());
      const grouped = Boolean(item.detailScope);
      const hasGroupMlbs = promotionScopeItems(item).length > 0;
      const enabled = DATA.promotionApi?.enabled === true && (exactMlb || (grouped && hasGroupMlbs));
      const mode = enabled ? '<span class="readonly-badge">BETA TRANSACIONAL COM CONFIRMACAO</span>' : '<span class="readonly-badge">ANALISE INFORMATIVA</span>';
      const action = enabled
        ? (grouped ? promotionScopePanelHtml(item) : promotionPanelHtml(item))
        : `<div class="muted">A promoção online exige o beta, uma conta selecionada e ao menos um anúncio MLB individual no grupo.</div>`;
      return `<div class="detail-block detail-block-wide price-signal">${{mode}}<h3>Hipotese de preco e promocao</h3><p>${{safe(analysis)}}</p><p><b>${{safe(suggestion)}}</b></p>${{action}}</div>`;
    }}
    function detailEvidence(item) {{
      const evidence = [
        `Confianca: ${{item.confidence || 'hipotese'}}`,
        ...((item.confidenceReasons || []).map(value => `Evidencia: ${{value}}`)),
        ...((item.validationPoints || []).map(value => `Validar: ${{value}}`))
      ];
      if (item.campaignRevenueAmbiguous) evidence.unshift('TACOS da campanha e orientativo: o mesmo MLB aparece em mais de uma campanha.');
      return evidence;
    }}
    function detailModalContent(item) {{
      if (activeDetailTab === 'performance') {{
        return dailyChartBlock(item) + (item.detailScope ? aggregateFactsBlock(item) : listingFactsBlock(item)) + (IS_OFFLINE ? '' : '<section class="detail-block" id="listing-stock-panel"></section>');
      }}
      if (activeDetailTab === 'diagnosis') {{
        return listBlock('Leitura e confianca', detailEvidence(item))
        + listBlock('Causas mais provaveis', item.diagnosisHypotheses)
        + listBlock('O que fazer agora', item.testOrder);
      }}
      if (activeDetailTab === 'promotions') return pricingPreviewBlock(item);
      const campaigns = campaignChildren(item);
      return campaigns || '<div class="detail-modal-empty">Nenhum detalhamento adicional de publicidade foi encontrado para este item.</div>';
    }}
    function detailModalScope(item) {{
      if (item.detailScope === 'sku') return 'SKU consolidado';
      if (item.detailScope === 'family') return 'Família consolidada';
      if (item.detailScope === 'mlbu') return 'Variação / MLBU consolidado';
      if (currentViewMode === 'campaign') return 'Campanha Ads';
      return 'Anúncio / condição de venda';
    }}
    function closeDetailModal() {{
      activeDetailKey = '';
      const modal = document.getElementById('detailModal');
      modal.classList.remove('open');
      modal.setAttribute('aria-hidden', 'true');
      document.body.classList.remove('detail-modal-open');
    }}
    function renderDetailModal() {{
      if (!activeDetailKey) return;
      const item = detailItems.get(activeDetailKey);
      if (!item) {{ closeDetailModal(); return; }}
      const modal = document.getElementById('detailModal');
      const title = item.title || item.sku || item.detailId || item.code || 'Leitura do produto';
      const identifiers = [detailModalScope(item), item.detailId || '', item.code || '', item.sku || ''].filter(Boolean).join(' · ');
      document.getElementById('detailModalIdentity').innerHTML = `${{productImage(item)}}<div class="detail-modal-title"><h2 id="detailModalHeading">${{safe(title)}}</h2><p>${{safe(identifiers)}}</p></div>`;
      const tabs = [
        ['performance', 'Desempenho'],
        ['diagnosis', 'Diagnóstico'],
        ['promotions', 'Promoções'],
        ['advertising', 'Publicidade']
      ];
      document.getElementById('detailModalTabs').innerHTML = tabs.map(([key, label]) => `<button type="button" data-detail-tab="${{key}}" class="${{activeDetailTab === key ? 'active' : ''}}">${{label}}</button>`).join('');
      const modalBody = document.getElementById('detailModalBody');
      modalBody.innerHTML = `<div class="detail-grid">${{detailModalContent(item)}}</div>`;
      if (!IS_OFFLINE && window.ListingStock) {{
        const leaves = [];
        const collect = row => row.children?.length ? row.children.forEach(collect) : leaves.push({{code:row.code,observation:row.listingObservation}});
        collect(item);
        window.ListingStock.render(document.getElementById('listing-stock-panel'),leaves,DATA.promotionApi?.csrfToken);
      }}
      if (itemDailyPending(item) && !item._dailyFailed && !item._dailyLoading) {{
        const requestedKey = activeDetailKey;
        loadItemDaily(item).then(() => {{ if (activeDetailKey === requestedKey) renderDetailModal(); }});
      }}
      modalBody.scrollTop = 0;
      modalBody.scrollLeft = 0;
      modal.classList.add('open');
      modal.setAttribute('aria-hidden', 'false');
      document.body.classList.add('detail-modal-open');
      document.querySelectorAll('[data-detail-tab]').forEach(button => button.addEventListener('click', () => {{
        activeDetailTab = button.dataset.detailTab;
        renderDetailModal();
      }}));
      const campaignSearch = modalBody.querySelector('[data-campaign-child-search]');
      if (campaignSearch) campaignSearch.addEventListener('input', event => {{
        campaignChildQuery = event.target.value;
        renderDetailModal();
        const updatedSearch = modalBody.querySelector('[data-campaign-child-search]');
        if (updatedSearch) {{ updatedSearch.focus(); updatedSearch.setSelectionRange(campaignChildQuery.length, campaignChildQuery.length); }}
      }});
      modalBody.querySelectorAll('[data-campaign-child-sort]').forEach(button => button.addEventListener('click', () => {{
        const key = button.dataset.campaignChildSort;
        campaignChildSort = {{ key, direction: campaignChildSort.key === key && campaignChildSort.direction === 'desc' ? 'asc' : 'desc' }};
        renderDetailModal();
      }}));
      activateDailyCharts();
      activatePromotionPanels();
    }}
    function openDetailModal(key) {{
      activeDetailKey = key;
      activeDetailTab = 'performance';
      campaignChildQuery = '';
      campaignChildSort = {{ key:'orders', direction:'desc' }};
      renderDetailModal();
      document.getElementById('detailModalClose').focus();
    }}
    function productParentSummary(children) {{
      const sum = key => children.reduce((total, item) => total + Number(item[key] || 0), 0);
      const totalRevenue = sum('totalRevenue');
      const units = sum('units');
      const investment = sum('investment');
      const adsRevenue = sum('adsRevenue');
      const impressions = sum('impressions');
      const clicks = sum('clicks');
      const adsSales = sum('adsSales');
      const tacosBaseRevenue = children.reduce(
        (total, item) => total + Number(item.tacosBaseRevenue ?? item.totalRevenue ?? 0), 0
      );
      const latest = children.reduce((current, item) => {{
        if (!item.lastSaleDate) return current;
        if (!current) return item;
        const itemTime = Date.parse(item.lastSaleDate);
        const currentTime = Date.parse(current.lastSaleDate);
        if (Number.isNaN(itemTime)) return current;
        if (Number.isNaN(currentTime)) return item;
        return itemTime > currentTime ? item : current;
      }}, null);
      const campaigns = new Set(children.map(item => item.campaign || item.adsCampaigns).filter(Boolean));
      const catalogs = new Set(children.map(item => item.catalogProductId).filter(Boolean));
      const skus = new Set(children.map(item => item.sku).filter(Boolean));
      const picturedChildren = children.filter(item => imageUrl(item.thumbnailUrl));
      const thumbnailSource = [...picturedChildren].sort((a, b) => (b.totalRevenue || 0) - (a.totalRevenue || 0))[0];
      const cvr = clicks ? adsSales / clicks : 0;
      const avgAdsOrder = adsSales ? adsRevenue / adsSales : (units ? totalRevenue / units : 0);
      return {{
        children,
        parentId: children[0].userProductId,
        sku: skus.size === 1 ? [...skus][0] : `${{skus.size}} SKUs`,
        optionCount: children.length,
        campaignCount: campaigns.size,
        catalogLabel: [...catalogs].join(', '),
        thumbnailUrl: thumbnailSource ? thumbnailSource.thumbnailUrl : '',
        thumbnailCount: picturedChildren.length,
        orders: sum('orders'), units, totalRevenue, adsRevenue, investment, impressions, clicks, adsSales, tacosBaseRevenue,
        lastSaleDate: latest ? latest.lastSaleDate : '',
        lastPrice: latest ? Number(latest.lastPrice || 0) : 0,
        avgSalePrice: units ? totalRevenue / units : 0,
        cpc: clicks ? investment / clicks : 0,
        ctr: impressions ? clicks / impressions : 0,
        adsCtrAvailable: impressions > 0 && children.every(item => item.adsCtrSourceComplete !== false),
        adsCvrAvailable: clicks > 0 && children.every(item => item.adsCvrSourceComplete !== false),
        salesCoverageComplete: children.every(item => item.salesCoverageComplete !== false),
        cvr,
        tacos: tacosBaseRevenue ? investment / tacosBaseRevenue : 0,
        roas: investment ? adsRevenue / investment : 0,
        maxCpc: avgAdsOrder && cvr ? avgAdsOrder * .03 * cvr : 0
      }};
    }}
    function imageUrl(value) {{
      if (!value) return '';
      try {{
        const parsed = new URL(String(value), window.location.href);
        if (parsed.protocol === 'http:') parsed.protocol = 'https:';
        return parsed.protocol === 'https:' ? parsed.href : '';
      }} catch (error) {{
        return '';
      }}
    }}
    function productImage(item) {{
      const url = imageUrl(item.thumbnailUrl);
      const count = Math.max(0, Number(item.thumbnailCount || 0));
      const badge = count > 1 ? `<span class="product-thumbnail-count">+${{count - 1}}</span>` : '';
      if (!url) return `<div class="product-thumbnail" aria-label="Imagem indisponivel">SEM<br>FOTO</div>`;
      return `<div class="product-thumbnail"><img src="${{safe(url)}}" alt="${{safe(item.title || item.sku || 'Produto')}}" loading="lazy" decoding="async" referrerpolicy="no-referrer" onerror="this.parentElement.textContent='SEM FOTO'">${{badge}}</div>`;
    }}
    function hierarchyKey(kind, id) {{
      return `${{currentViewMode}}|${{kind}}|${{id}}`;
    }}
    function productImageWithToggle(item, key, expanded, label, kind) {{
      return `<div class="product-image-control">${{productImage(item)}}<button class="hierarchy-toggle" type="button" data-hierarchy-toggle="${{safe(key)}}" data-hierarchy-kind="${{safe(kind)}}" aria-expanded="${{expanded ? 'true' : 'false'}}" aria-label="${{safe(expanded ? 'Recolher ' + label : 'Expandir ' + label)}}" title="${{safe(expanded ? 'Recolher ' + label : 'Expandir ' + label)}}">${{expanded ? '−' : '+'}}</button></div>`;
    }}
    function aggregateDetailRows(item, label) {{
      const key = detailKey(item);
      detailItems.set(key, item);
      const article = String(label).toUpperCase() === 'SKU' ? 'do' : 'da';
      return `<tr class="aggregate-reading-row"><td colspan="18"><div class="decision-wrap"><div class="decision-summary-main"><span class="summary-chip">Leitura consolidada</span><div class="decision-teaser">${{safe(item.diagnosticSummary)}}</div></div><div class="decision-summary-side"><button class="secondary-action detail-toggle" type="button" data-detail-toggle="${{safe(key)}}">Ver leitura ${{article}} ${{safe(label)}}</button></div></div></td></tr>`;
    }}
    function productParentRow(item, key, expanded) {{
      return `<tr class="product-parent-row variation-parent-row">
        <td>${{productImageWithToggle(item, key, expanded, 'MLBU', 'mlbu')}}</td>
        <td><span class="code">${{safe(item.sku || '(sem SKU)')}}</span><div class="muted">Variação / produto</div></td>
        <td class="text-cell"><div class="copyline"><span class="code">${{safe(item.parentId)}}</span>${{copyButton(item.parentId, 'MLBU')}}</div><div class="title">Resumo consolidado de ${{num(item.optionCount)}} condições</div>${{listingOfferUnderTitle(item,item.children || [])}}</td>
        <td>${{groupedAbcBadge('MLBU', accountGroupAbc.mlbu.get(String(item.detailId || '')))}}</td>
        <td class="text-cell">${{num(item.campaignCount)}} campanha(s) Ads<div class="muted">campanhas individuais preservadas</div>${{campaignConfigInline(item)}}</td>
        <td class="text-cell">${{safe(item.parentId)}} · ${{num(item.optionCount)}} opcao(oes)<div class="muted">${{safe(item.catalogLabel)}}</div></td>
        <td class="num">${{currentOfferPrice(item) ? brl(currentOfferPrice(item)) : '-'}}<div class="muted">preço no snapshot Ads; não é consulta da promoção ativa</div><div class="muted">${{item.lastSalePrice ? 'ultima venda: ' + brl(item.lastSalePrice) : ''}}</div>${{priceMetaLine(item, 'media vendida')}}<div class="muted">${{item.lastSaleDate ? safe(formatLastSaleDate(item.lastSaleDate)) : ''}}</div></td>
        <td class="num">${{num(item.orders || 0)}}</td><td class="num">${{num(item.units || 0)}}</td><td class="num">${{revenueText(item)}}</td><td class="metrics-7d-cell">${{performance7dInline(item.children || [item])}}</td><td class="num">${{brl(item.adsRevenue || 0)}}</td><td class="num">${{brl(item.investment || 0)}}</td>
        <td class="num">${{brl(item.cpc || 0)}}<div class="muted">max ${{brl(item.maxCpc || 0)}}</div></td><td class="num">${{ctrText(item)}}</td><td class="num">${{cvrText(item)}}</td><td class="num">${{tacosText(item)}}</td><td class="num">${{(item.roas || 0).toLocaleString('pt-BR', {{minimumFractionDigits:2, maximumFractionDigits:2}})}}</td>
      </tr>`;
    }}
    function familyParentRow(group, item, key, expanded) {{
      const variationCount = new Set(group.children.map(child => child.userProductId).filter(Boolean)).size;
      const familyLabel = group.familyName || `Família ${{group.familyId}}`;
      return `<tr class="product-parent-row family-parent-row">
        <td>${{productImageWithToggle(item, key, expanded, 'família', 'family')}}</td>
        <td><span class="code">${{safe(familyLabel)}}</span><div class="muted">Família do produto</div></td>
        <td class="text-cell"><div class="copyline"><span class="code">${{safe(group.familyId)}}</span>${{copyButton(group.familyId, 'Família')}}</div><div class="title">Resumo de ${{num(variationCount)}} variação(ões) e ${{num(group.children.length)}} condição(ões)</div>${{listingOfferUnderTitle(item,group.children)}}</td>
        <td>${{groupedAbcBadge('FAMÍLIA', accountGroupAbc.family.get(String(group.familyId || '')))}}</td>
        <td class="text-cell">${{num(item.campaignCount)}} campanha(s) Ads<div class="muted">campanhas individuais preservadas</div></td>
        <td class="text-cell">${{num(variationCount)}} MLBU(s)<div class="muted">${{num(group.children.length)}} MLB(s)</div></td>
        <td class="num">${{item.lastPrice ? brl(item.lastPrice) : '-'}}${{priceMetaLine(item, 'media vendida')}}<div class="muted">${{item.lastSaleDate ? safe(formatLastSaleDate(item.lastSaleDate)) : ''}}</div></td>
        <td class="num">${{num(item.orders || 0)}}</td><td class="num">${{num(item.units || 0)}}</td><td class="num">${{revenueText(item)}}</td><td class="metrics-7d-cell">${{performance7dInline(group.children)}}</td><td class="num">${{brl(item.adsRevenue || 0)}}</td><td class="num">${{brl(item.investment || 0)}}</td>
        <td class="num">${{brl(item.cpc || 0)}}<div class="muted">max ${{brl(item.maxCpc || 0)}}</div></td><td class="num">${{ctrText(item)}}</td><td class="num">${{cvrText(item)}}</td><td class="num">${{tacosText(item)}}</td><td class="num">${{(item.roas || 0).toLocaleString('pt-BR', {{minimumFractionDigits:2, maximumFractionDigits:2}})}}</td>
      </tr>`;
    }}
    function skuParentRow(sku, key, expanded) {{
      const children = sku.children || [];
      const summary = children.length ? productParentSummary(children) : sku;
      const familyCount = new Set(children.map(item => item.familyId).filter(Boolean)).size;
      const variationCount = new Set(children.map(item => item.userProductId).filter(Boolean)).size;
      const mlbCount = new Set(children.map(item => item.code).filter(Boolean)).size;
      const item = {{ ...sku, ...summary, sku:sku.sku || summary.sku || '(sem SKU)' }};
      return `<tr class="product-parent-row sku-parent-row">
        <td>${{productImageWithToggle(item, key, expanded, 'SKU', 'sku')}}</td>
        <td><span class="code">${{safe(item.sku)}}</span><div class="muted">SKU pai</div></td>
        <td class="text-cell"><div class="copyline"><span class="code">${{safe(item.sku)}}</span>${{copyButton(item.sku,'SKU')}}</div><div class="title">Resumo consolidado de ${{num(children.length)}} registro(s)</div>${{listingOfferUnderTitle(item,children)}}</td>
        <td><span class="summary-chip">SKU PAI</span></td>
        <td class="text-cell">${{num(summary.campaignCount || 0)}} campanha(s) Ads<div class="muted">campanhas individuais preservadas</div></td>
        <td class="text-cell">${{num(familyCount)}} família(s) · ${{num(variationCount)}} MLBU(s)<div class="muted">${{num(mlbCount)}} MLB(s)</div></td>
        <td class="num">${{currentOfferPrice(item) ? brl(currentOfferPrice(item)) : '-'}}<div class="muted">preço no snapshot Ads; não é consulta da promoção ativa</div><div class="muted">${{item.lastSalePrice ? 'ultima venda: ' + brl(item.lastSalePrice) : ''}}</div>${{priceMetaLine(item,'media vendida')}}<div class="muted">${{item.lastSaleDate ? safe(formatLastSaleDate(item.lastSaleDate)) : ''}}</div></td>
        <td class="num">${{num(item.orders || 0)}}</td><td class="num">${{num(item.units || 0)}}</td><td class="num">${{revenueText(item)}}</td><td class="metrics-7d-cell">${{performance7dInline(children)}}</td><td class="num">${{brl(item.adsRevenue || 0)}}</td><td class="num">${{brl(item.investment || 0)}}</td>
        <td class="num">${{brl(item.cpc || 0)}}<div class="muted">max ${{brl(item.maxCpc || 0)}}</div></td><td class="num">${{ctrText(item)}}</td><td class="num">${{cvrText(item)}}</td><td class="num">${{tacosText(item)}}</td><td class="num">${{(item.roas || 0).toLocaleString('pt-BR', {{minimumFractionDigits:2, maximumFractionDigits:2}})}}</td>
      </tr>`;
    }}
    function productGroupNote(optionCount) {{
      return `<tr class="product-group-note"><td colspan="18"><b>Mesmo produto:</b> pai e ${{num(optionCount)}} condicao(oes) de venda no mesmo quadro. Valores do pai sao consolidados e as taxas sao recalculadas sobre os totais.</td></tr>`;
    }}
    function splitByMlbu(rows) {{
      const groups = new Map();
      rows.forEach((item, index) => {{
        const parentId = item.userProductId || '';
        const key = parentId ? `parent:${{parentId}}` : `item:${{item.code || index}}`;
        if (!groups.has(key)) groups.set(key, {{ parentId, children:[] }});
        groups.get(key).children.push(item);
      }});
      return [...groups.values()];
    }}
    function splitByFamily(rows) {{
      const groups = new Map();
      rows.forEach((item, index) => {{
        const familyId = item.familyId || '';
        const key = familyId ? `family:${{familyId}}` : `item:${{item.code || index}}`;
        if (!groups.has(key)) groups.set(key, {{ familyId, familyName:item.familyName || '', children:[] }});
        groups.get(key).children.push(item);
      }});
      return [...groups.values()];
    }}
    function abcByAccountGroups(groups, idField) {{
      const ranked = groups.map(group => ({{
        id: String(group[idField] || ''),
        revenue: group.children.reduce((sum, item) => sum + (Number(item.totalRevenue) || 0), 0)
      }})).sort((a, b) => b.revenue - a.revenue);
      const total = ranked.reduce((sum, group) => sum + group.revenue, 0);
      const classes = new Map();
      let cumulative = 0;
      for (const group of ranked) {{
        cumulative += group.revenue;
        if (group.id) classes.set(group.id, total ? (cumulative / total <= 0.80 ? 'A' : cumulative / total <= 0.95 ? 'B' : 'C') : 'C');
      }}
      return classes;
    }}
    const accountGroupAbc = {{
      family: abcByAccountGroups(splitByFamily(DATA.items || []), 'familyId'),
      mlbu: abcByAccountGroups(splitByMlbu(DATA.items || []), 'parentId')
    }};
    function groupedAbcBadge(label, value) {{
      return value
        ? `<span class="${{abcClass(value)}}" title="Curva ABC pelo faturamento do grupo no período, comparada com todos os grupos deste nível na conta; independente do filtro atual">${{safe(label)}} ${{value}}</span>`
        : `<span class="summary-chip">${{safe(label)}} N/D</span>`;
    }}
    function splitHybrid(rows) {{
      const groups = new Map();
      rows.forEach((item, index) => {{
        const familyId = item.familyId || '';
        const parentId = item.userProductId || '';
        const code = item.code || '';
        const sku = item.sku || '';
        const kind = familyId ? 'family' : parentId ? 'variation' : code ? 'mlb' : 'sku';
        const identity = familyId || parentId || code || sku || String(index);
        const key = `${{kind}}:${{identity}}`;
        if (!groups.has(key)) groups.set(key, {{
          kind,
          familyId,
          familyName:item.familyName || '',
          parentId,
          sku,
          children:[]
        }});
        groups.get(key).children.push(item);
      }});
      return [...groups.values()];
    }}
    function compareTableItems(a, b) {{
      if (!sortState.key || sortState.direction === 0) return 0;
      const getter = sortKeys[sortState.key];
      const av = getter(a); const bv = getter(b);
      if (typeof av === 'number' || typeof bv === 'number') return sortState.direction === 1 ? (bv - av) : (av - bv);
      return sortState.direction === 1 ? String(bv).localeCompare(String(av), 'pt-BR') : String(av).localeCompare(String(bv), 'pt-BR');
    }}
    function defaultTableSort(viewMode = currentViewMode) {{
      return viewMode === 'hybrid'
        ? {{ key:'revenue', direction:1 }}
        : {{ key:'investment', direction:1 }};
    }}
    function groupSortItem(group) {{
      const first = group.children[0] || {{}};
      const summary = productParentSummary(group.children);
      return {{
        ...first,
        ...summary,
        code: group.familyId || group.parentId || first.code || group.sku || '',
        currentPrice: summary.lastPrice || first.currentPrice || first.lastPrice || 0
      }};
    }}
    function uniqueValues(children, key) {{
      return [...new Set(children.flatMap(item => item[key] || []).filter(Boolean))];
    }}
    function aggregateDetailItem(children, meta) {{
      const summary = productParentSummary(children);
      const representative = [...children].sort((a, b) => Number(b.totalRevenue || 0) - Number(a.totalRevenue || 0))[0] || {{}};
      const adsDependency = summary.totalRevenue > 0 ? summary.adsRevenue / summary.totalRevenue : 0;
      return {{
        ...representative,
        ...summary,
        children,
        detailScope:meta.scope,
        detailId:meta.id,
        code:meta.id,
        title:meta.title,
        sku:meta.sku || summary.sku,
        currentPrice:summary.lastPrice || 0,
        lastSalePrice:summary.lastPrice || 0,
        action:'Leitura consolidada',
        diagnosticSummary:`Consolidado de ${{num(children.length)}} condição(ões) de venda. Valores absolutos somados e taxas recalculadas sobre os totais.`,
        adsDependencyLabel:`Dependência Ads ${{pct(adsDependency)}}`,
        alerts:uniqueValues(children, 'alerts'),
        confidenceReasons:uniqueValues(children, 'confidenceReasons'),
        validationPoints:uniqueValues(children, 'validationPoints'),
        diagnosisHypotheses:uniqueValues(children, 'diagnosisHypotheses'),
        testOrder:uniqueValues(children, 'testOrder'),
        confidence:children.every(item => item.confidence === 'confirmado') ? 'confirmado' : 'hipótese consolidada',
        campaignRevenueAmbiguous:children.some(item => item.campaignRevenueAmbiguous),
        salesCoverageComplete:children.every(item => item.salesCoverageComplete !== false),
      }};
    }}
    function sortedGroups(groups) {{
      return [...groups].sort((a, b) => compareTableItems(groupSortItem(a), groupSortItem(b)));
    }}
    function mlbuGroupRows(group, forceParent = false, includeNote = true) {{
      if (group.parentId && (forceParent || group.children.length > 1)) {{
        const key = hierarchyKey('mlbu', group.parentId);
        const expanded = mlbuExpanded.has(key);
        const item = aggregateDetailItem(group.children, {{scope:'mlbu', id:group.parentId, title:`Variação/MLBU ${{group.parentId}}`}});
        return productParentRow(item, key, expanded)
          + aggregateDetailRows(item, 'variação/MLBU')
          + (expanded ? group.children.map(child => row(child, 'product-child-row')).join('') + (includeNote ? productGroupNote(group.children.length) : '') : '');
      }}
      return group.children.map(item => row(item)).join('');
    }}
    function mlbuGroupBody(group, forceParent = false) {{
      const grouped = group.parentId && (forceParent || group.children.length > 1);
      return `<tbody${{grouped ? ' class="product-group variation-group"' : ''}}>${{mlbuGroupRows(group, forceParent)}}</tbody>`;
    }}
    function familyGroupBody(group) {{
      const variationGroups = splitByMlbu(group.children);
      if (!group.familyId) return variationGroups.map(item => mlbuGroupBody(item, true)).join('');
      const key = hierarchyKey('family', group.familyId);
      const expanded = familyExpanded.has(key);
      const familyLabel = group.familyName || `Família ${{group.familyId}}`;
      const item = aggregateDetailItem(group.children, {{scope:'family', id:group.familyId, title:familyLabel}});
      return `<tbody class="product-group family-group">${{familyParentRow(group, item, key, expanded)}}${{aggregateDetailRows(item, 'família')}}${{expanded ? variationGroups.map(variation => mlbuGroupRows(variation, true, false)).join('') : ''}}</tbody>`;
    }}
    function groupedFamilyBodies(rows) {{
      return sortedGroups(splitByFamily(rows)).map(familyGroupBody).join('');
    }}
    function groupedVariationBodies(rows) {{
      return sortedGroups(splitByMlbu(rows)).map(item => mlbuGroupBody(item, true)).join('');
    }}
    function hybridGroupBody(group) {{
      if (group.kind === 'family') return familyGroupBody(group);
      if (group.kind === 'variation') return mlbuGroupBody(group, true);
      return groupedMlbBodies(group.children);
    }}
    function groupedHybridBodies(rows) {{
      return sortedGroups(splitHybrid(rows)).map(hybridGroupBody).join('');
    }}
    function groupedMlbBodies(rows) {{
      const groups = new Map();
      rows.forEach((item, index) => {{
        const key = item.code || `sem-mlb-${{index}}`;
        if (!groups.has(key)) groups.set(key, []);
        groups.get(key).push(item);
      }});
      return [...groups].map(([code, children]) => {{
        if (children.length === 1) return `<tbody>${{row(children[0])}}</tbody>`;
        const item = aggregateDetailItem(children, {{scope:'mlb', id:code, title:`Anúncio ${{code}}`}});
        if (children.some(child => child.priceStatus === 'pending_legacy_quote')) {{
          item.priceStatus = 'pending_legacy_quote';
          item.currentPrice = 0;
        }} else if (children.every(child => child.priceStatus === 'verified_legacy_multisku') &&
                   children.every(child => Math.abs(Number(child.currentPrice) - Number(children[0].currentPrice)) < 0.01)) {{
          item.priceStatus = 'verified_legacy_multisku';
          item.currentPrice = children[0].currentPrice;
          item.priceUpdatedAt = children[0].priceUpdatedAt;
          item.variationSkus = children[0].variationSkus;
        }}
        item.campaignRevenueAmbiguous = true;
        item.campaign = `${{num(children.length)}} linhas Ads · atribuição por campanha N/D`;
        item.campaignId = '';
        item.campaignName = '';
        item.campaignBudget = null;
        item.campaignTargetRoas = null;
        item.diagnosticSummary = `Consolidado do MLB ${{code}}: ${{num(children.length)}} linhas de Ads preservadas; vendas e unidades do MLB contadas uma vez. Atribuição por campanha não comprovada.`;
        return `<tbody class="product-group mlb-group">${{row(item)}}${{aggregateDetailRows(item, 'MLB')}}<tr class="product-group-note"><td colspan="18">Linhas de Ads preservadas no detalhe. TACOS e unidades calculados sobre o MLB inteiro; não há atribuição comprovada por SKU ou campanha.</td></tr></tbody>`;
      }}).join('');
    }}
    function groupedSkuBodies(rows) {{
      return rows.map(sku => {{
        const children = sku.children || [];
        if (!children.length) return `<tbody>${{row(sku)}}</tbody>`;
        const key = hierarchyKey('sku', sku.skuIsReference ? `mlb:${{sku.code}}` : sku.sku || 'sem-sku');
        const expanded = skuExpanded.has(key);
        const detailId = sku.skuIsReference ? `mlb:${{sku.code}}` : sku.sku;
        const item = aggregateDetailItem(children, {{scope:'sku', id:detailId, title:sku.skuIsReference ? `MLB ${{sku.code}} · SKU de referência ${{sku.sku}}` : `SKU ${{sku.sku}}`, sku:sku.sku}});
        const scopeNote = sku.skuIsReference ? 'SKU apenas de referência: vendas e unidades pertencem ao MLB inteiro, não à variação exibida.' : 'SKU pai: valores absolutos consolidados e taxas recalculadas.';
        const summary = `<tbody class="product-group sku-group">${{skuParentRow(sku, key, expanded)}}${{aggregateDetailRows(item, 'SKU')}}<tr class="product-group-note"><td colspan="18">${{safe(scopeNote)}} Use + para abrir o detalhamento estrutural.</td></tr></tbody>`;
        const details = expanded ? sortedGroups(splitByFamily(children)).map(familyGroupBody).join('') : '';
        return summary + details;
      }}).join('');
    }}
    function listingOfferUnderTitle(item, children = []) {{
      const price = currentOfferPrice(item);
      const stock = !IS_OFFLINE && window.ListingStock
        ? (children.length > 1 ? ['Estoque por condição — consulte em Ver leitura']
          : window.ListingStock.describe((children[0] || item).listingObservation).slice(0,2)) : [];
      return `<div class="listing-offer-under-title"><b>Preço: ${{price ? brl(price) : 'N/D'}}</b>${{stock.map(line=>`<small class="muted">${{safe(line)}}</small>`).join('')}}</div>`;
    }}
    function row(item, extraClass = '') {{
      const key = detailKey(item);
      detailItems.set(key, item);
      const campaignMode = currentViewMode === 'campaign';
      const abcValue = campaignMode ? item.abcCampaign : currentViewMode === 'sku' ? item.abcSku : item.abcCode;
      const abcPrefix = campaignMode ? 'CAMP' : currentViewMode === 'sku' ? 'SKU' : 'MLB';
      const tacosNote = item.salesCoverageComplete === false ? 'vendas parciais' : item.campaignRevenueAmbiguous ? 'atribuicao ambigua' : '';
      return `<tr class="main-row ${{extraClass}}">
        <td>${{productImage(item)}}</td>
        <td><div class="copyline"><span class="code">${{safe(item.sku || '(sem SKU)')}}</span>${{copyButton(item.sku, 'SKU')}}</div><div class="muted">${{safe(skuScopeNote(item))}}</div>${{item.listingObservation?.identity?.status === 'last_known' ? `<small class="muted">Identificação última conhecida: ${{safe(item.listingObservation.identity.observed_at || 'data não informada')}}</small>` : ''}}<div class="muted">${{item.adCount ? item.adCount + ' anuncios' : ''}}</div>${{campaignMode ? '' : listingBadges(item)}}</td>
        <td class="text-cell"><div class="copyline"><span class="code">${{safe(item.allCodes || item.code || '')}}</span>${{copyButton(item.allCodes || item.code, 'MLB')}}</div><div class="title">${{safe(campaignMode ? (item.topInvestmentLabel || item.title || '') : (item.title || ''))}}</div>${{campaignMode ? '' : listingOfferUnderTitle(item)}}</td>
        <td><span class="${{abcClass(abcValue)}}">${{abcPrefix}} ${{abcValue || 'C'}}</span></td>
        <td class="text-cell">${{safe(item.campaign || item.adsCampaigns || 'Sem campanha')}}<div class="muted">${{safe(item.campaignStatus || '')}}</div>${{campaignMode ? '' : campaignConfigInline(item)}}</td>
        <td class="text-cell">${{safe(item.conditionLabel || 'Sem vinculo MLBU')}}<div class="muted">${{safe(item.catalogLabel || '')}}</div></td>
        <td class="num">${{currentOfferPrice(item) ? brl(currentOfferPrice(item)) : 'N/D'}}<div class="muted">${{['verified_legacy_multisku', 'verified_official_quote'].includes(item.priceStatus) ? 'preço efetivo oficial do MLB; validado ' + safe(item.priceUpdatedAt) : item.priceStatus === 'pending_legacy_quote' ? 'preço atual pendente de revalidação da API' : 'preço no snapshot Ads; não é consulta da promoção ativa'}}</div><div class="muted">${{item.lastSalePrice ? 'ultima venda: ' + brl(item.lastSalePrice) : ''}}</div>${{priceMetaLine(item, 'media vendida')}}${{historicalGrossProfitHtml(item)}}<div class="muted">${{item.lastSaleDate ? safe(formatLastSaleDate(item.lastSaleDate)) : ''}}</div></td>
        <td class="num">${{num(item.orders || 0)}}</td><td class="num">${{num(item.units || 0)}}</td><td class="num">${{revenueText(item)}}</td><td class="metrics-7d-cell">${{performance7dInline(item)}}</td><td class="num">${{brl(item.adsRevenue || 0)}}</td><td class="num">${{brl(item.investment || 0)}}</td>
        <td class="num">${{brl(item.cpc || 0)}}<div class="muted">max ${{brl(item.maxCpc || 0)}}</div></td>
        <td class="num">${{ctrText(item)}}<div class="muted">${{safe(item.ctrClass || '')}}</div></td><td class="num">${{cvrText(item)}}<div class="muted">${{safe(item.cvrClass || '')}}</div></td>
        <td class="num">${{tacosText(item)}}<div class="muted">${{safe(tacosNote)}}</div></td><td class="num">${{(item.roas || 0).toLocaleString('pt-BR', {{minimumFractionDigits:2, maximumFractionDigits:2}})}}</td>
      </tr>
      <tr class="decision-row"><td colspan="18"><div class="decision-wrap">
        <div class="decision-summary-main"><span class="pill ${{actionClass(item.action)}}">${{safe(item.action)}}</span><div class="decision-teaser"><b>Diagnostico:</b> ${{safe(item.diagnosticSummary || item.recommendation || item.reason || 'Sem leitura adicional.')}}</div></div>
        <div class="decision-summary-side"><span class="summary-chip">${{safe(item.adsDependencyLabel || 'Dependencia nao calculada')}}</span><span class="summary-chip">Alerta principal: ${{safe((item.alerts || [])[0] || 'Sem alerta')}}</span><button class="secondary-action detail-toggle" type="button" data-detail-toggle="${{safe(key)}}">Ver leitura</button></div>
      </div></td></tr>`;
    }}
    function performance7dInline(source) {{
      const byCode = new Map();
      function add(item) {{
        if (item.children && item.children.length) item.children.forEach(add);
        else if (item.code && !byCode.has(item.code)) byCode.set(item.code, item);
      }}
      (Array.isArray(source) ? source : [source]).forEach(add);
      const items = [...byCode.values()];
      const first = items[0] && items[0].performance7d;
      const offlineNote = first?.source === 'offline_xlsx_observation'
        ? '<div class="metrics-float-note">XLSX: pedidos por anuncio observados no arquivo, conforme os estados exportados. Dias sem linhas nao comprovam ausencia de vendas na API. Nao e dado ao vivo nem cobertura certificada.</div>' : '';
      const sameWindow = first && ['date_from', 'previous_to', 'current_from', 'date_to'].every(key => /^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$/.test(first[key] || '')) && items.every(item => item.performance7d &&
        ['date_from', 'previous_to', 'current_from', 'date_to'].every(key => item.performance7d[key] === first[key]));
      function sumMetric(name, period) {{
        if (!sameWindow) return null;
        const values = items.map(item => item.performance7d[name]);
        if (values.some(value => !value || value.complete !== true || !Number.isFinite(value[period]) || value[period] < 0)) return null;
        return values.reduce((sum, value) => sum + value[period], 0);
      }}
      const sales = sumMetric('sales', 'current');
      const priorSales = sumMetric('sales', 'previous');
      const units = sumMetric('units', 'current');
      const priorUnits = sumMetric('units', 'previous');
      const visits = sumMetric('visits', 'current');
      const priorVisits = sumMetric('visits', 'previous');
      const formatted = value => value.toLocaleString('pt-BR', {{maximumFractionDigits:1}});
      const conversion = sales !== null && visits > 0 ? sales / visits * 100 : null;
      const priorConversion = priorSales !== null && priorVisits > 0 ? priorSales / priorVisits * 100 : null;
      function trend(value, previous, points = false) {{
        if (value === null || previous === null || (!points && previous === 0)) return '';
        const delta = points ? value - previous : (value / previous - 1) * 100;
        if (!Number.isFinite(delta)) return '';
        const arrow = delta > 0 ? '▲' : delta < 0 ? '▼' : '•';
        return ` <small class="${{delta < 0 ? 'down' : delta > 0 ? 'up' : 'muted'}}">${{arrow}} ${{formatted(Math.abs(delta))}}${{points ? ' pp' : '%'}}</small>`;
      }}
      const dateLabel = value => /^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$/.test(value || '') ? value.split('-').reverse().join('/') : 'N/D';
      function tipRow(label, current, previous, points = false) {{
        const available = current !== null && previous !== null;
        const difference = available ? current - previous : null;
        const variation = !available ? null : points ? difference : previous > 0 ? difference / previous * 100 : current === 0 ? 0 : null;
        const signed = value => `${{value > 0 ? '+' : value < 0 ? '−' : ''}}${{formatted(Math.abs(value))}}`;
        const suffix = points ? '%' : '';
        return `<span>${{label}}</span><span>${{previous === null ? 'N/D' : formatted(previous) + suffix}}</span><b>${{current === null ? 'N/D' : formatted(current) + suffix}}</b><span class="${{difference < 0 ? 'down' : difference > 0 ? 'up' : ''}}">${{difference === null ? 'N/D' : signed(difference) + (points ? ' pp' : '')}}</span><span class="${{variation < 0 ? 'down' : variation > 0 ? 'up' : ''}}">${{variation === null ? 'N/D' : signed(variation) + (points ? ' pp' : '%')}}</span>`;
      }}
      if (typeof IS_OFFLINE !== 'undefined' && IS_OFFLINE) {{
        if (sales === null || (sales === 0 && !priorSales)) return '';
        const offlineTip = `<strong>Vendas por anúncio no arquivo</strong><div class="metrics-float-period">Atual: ${{dateLabel(first?.current_from)}} a ${{dateLabel(first?.date_to)}}<br>Anterior: ${{dateLabel(first?.date_from)}} a ${{dateLabel(first?.previous_to)}}</div><div class="metrics-float-note">Dias sem linhas no XLSX não comprovam ausência de vendas na conta.</div>`;
        return `<div class="metrics-7d" tabindex="0" aria-label="Comparação de vendas dos últimos 7 dias" data-metrics-tip="${{encodeURIComponent(offlineTip)}}"><span>Vendas 7d: <b>${{formatted(sales)}}</b>${{trend(sales, priorSales)}}</span></div>`;
      }}
      const escape = value => String(value ?? '').replace(/[&<>"']/g, ch => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[ch]));
      const codes = items.map(item => escape(item.code)).join(', ');
      const groups = [...new Set(items.flatMap(item => [item.familyId, item.userProductId, item.parentId]).filter(Boolean))].map(escape).join(', ');
      const updated = items.map(item => item.performance7d?.units?.observed_at || item.performance7d?.sales?.observed_at).filter(Boolean).sort();
      const period = sameWindow ? `${{dateLabel(first?.current_from)}} a ${{dateLabel(first?.date_to)}}` : 'N/D — janelas incompatíveis';
      function dailyComparison() {{
        if (!sameWindow) return '';
        const metricDays = [...new Set(items.flatMap(item => Object.keys(item.performance7d?.sales?.daily || {{}}).concat(Object.keys(item.performance7d?.units?.daily || {{}}))))].sort();
        if (!metricDays.length) return '<div>Detalhamento diário indisponível nesta versão da fonte.</div>';
        const daily = (metric, day) => {{
          const values = items.map(item => item.performance7d?.[metric]?.daily?.[day]);
          return values.every(value => Number.isFinite(value) && value >= 0) ? formatted(values.reduce((a,b) => a+b, 0)) : 'N/D';
        }};
        return `<details><summary>Conferir dias observados</summary><table><thead><tr><th>Dia</th><th>Pedidos</th><th>Peças</th></tr></thead><tbody>${{metricDays.filter(day => day >= first.date_from && day <= first.date_to && /^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}$/.test(day)).map(day => `<tr><td>${{dateLabel(day)}}</td><td>${{daily('sales', day)}}</td><td>${{daily('units', day)}}</td></tr>`).join('')}}</tbody></table></details>`;
      }}
      const context = `<div class="metrics-float-note">Atual: ${{period}}. Anterior: ${{dateLabel(first?.date_from)}} a ${{dateLabel(first?.previous_to)}}. 7 dias encerrados; America/Sao_Paulo. Independente do filtro geral.</div><div class="metrics-float-note">${{items.length}} condição(ões) de venda — MLB: ${{codes}}${{groups ? '; Família/MLBU atual: ' + groups : ''}}. Fonte: cache diário persistido; não é leitura ao vivo. Última observação: ${{escape(updated[updated.length - 1] || 'não informada')}}. Pertencimento histórico não comprovado pelos metadados atuais.</div>`;
      const tip = `<strong>Em comparação ao período anterior:</strong><div class="metrics-float-grid"><span></span><span class="muted">Anterior</span><span class="muted">Atual</span><span class="muted">Diferença</span><span class="muted">Variação</span>${{tipRow('Pedidos', sales, priorSales)}}${{tipRow('Peças', units, priorUnits)}}${{tipRow('Visitas', visits, priorVisits)}}${{tipRow('Conversão', conversion, priorConversion, true)}}</div>${{context}}${{dailyComparison()}}<div class="metrics-float-note">Pedidos não são peças. Soma por MLB não é total de pedidos únicos da conta. Conversão = pedidos ÷ visitas, não visitantes únicos. Variação da conversão em pontos percentuais. N/D indica fonte ou histórico incompleto. Comparação com o Mercado Livre não reconciliada quando identidade, datas ou métrica diferirem. Limites horários e critérios de cancelamento/devolução da tela Mercado Livre não comprovados por esta leitura diária.</div>`;
      return `<div class="metrics-7d" tabindex="0" aria-label="Comparação de desempenho dos últimos 7 dias" data-metrics-tip="${{encodeURIComponent(tip)}}"><span>Pedidos 7d: <b>${{sales === null ? 'N/D' : formatted(sales)}}</b>${{trend(sales, priorSales)}}</span>
        <span>Peças 7d: <b>${{units === null ? 'N/D' : formatted(units)}}</b>${{trend(units, priorUnits)}}</span>
        <span>Visitas: <b>${{visits === null ? 'N/D' : formatted(visits)}}</b>${{trend(visits, priorVisits)}}</span>
        <span>Conversão: <b>${{conversion === null ? 'N/D' : formatted(conversion) + '%'}}</b>${{trend(conversion, priorConversion, true)}}</span>
        <small>${{period}} · dias encerrados<br>Independente do filtro geral</small></div>`;
    }}
    let metricsFloat = null, metricsAnchor = null;
    function hideMetricsFloat() {{
      if (metricsFloat) metricsFloat.hidden = true;
      if (metricsAnchor) metricsAnchor.removeAttribute('aria-describedby');
      metricsAnchor = null;
    }}
    function showMetricsFloat(anchor) {{
      if (!metricsFloat) {{
        metricsFloat = document.createElement('div');
        metricsFloat.className = 'metrics-float';
        metricsFloat.id = 'metrics-comparison-tooltip';
        metricsFloat.setAttribute('role', 'tooltip');
        document.body.appendChild(metricsFloat);
      }}
      if (metricsAnchor && metricsAnchor !== anchor) metricsAnchor.removeAttribute('aria-describedby');
      metricsAnchor = anchor;
      metricsFloat.className = 'metrics-float' + (anchor.hasAttribute('data-promotion-margin-tip') ? ' promotion-margin-float' : '');
      metricsFloat.innerHTML = decodeURIComponent(anchor.dataset.metricsTip);
      metricsFloat.hidden = false;
      anchor.setAttribute('aria-describedby', metricsFloat.id);
      const rect = anchor.getBoundingClientRect(), box = metricsFloat.getBoundingClientRect();
      metricsFloat.style.left = Math.max(12, Math.min(innerWidth - box.width - 12, rect.left)) + 'px';
      metricsFloat.style.top = Math.max(12, rect.top - box.height - 10 >= 12 ? rect.top - box.height - 10 : Math.min(innerHeight - box.height - 12, rect.bottom + 10)) + 'px';
    }}
    document.addEventListener('pointerover', event => {{ const anchor = event.target.closest('[data-metrics-tip]'); if (anchor) showMetricsFloat(anchor); }});
    document.addEventListener('pointerout', event => {{ if (metricsAnchor && !metricsAnchor.contains(event.relatedTarget)) hideMetricsFloat(); }});
    document.addEventListener('focusin', event => {{ const anchor = event.target.closest('[data-metrics-tip]'); if (anchor) showMetricsFloat(anchor); }});
    document.addEventListener('focusout', hideMetricsFloat);
    document.addEventListener('keydown', event => {{ if (event.key === 'Escape') hideMetricsFloat(); }});
    document.addEventListener('click', event => {{ const anchor = event.target.closest('[data-metrics-tip]'); if (anchor) showMetricsFloat(anchor); else hideMetricsFloat(); }});
    window.addEventListener('scroll', hideMetricsFloat, true);
    window.addEventListener('resize', hideMetricsFloat);
    function renderTable() {{
      if (!IS_OFFLINE && window.ListingStock) {{
        const observations=[];
        const visit=row=>{{observations.push(row.listingObservation);(row.children||[]).forEach(visit);}};
        for(const key of ['items','skuAds','campaignAds']) (DATA[key]||[]).forEach(visit);
        window.ListingStock.watchExpiry('main-table',observations,renderTable);
      }}
      renderAlerts();
      detailItems.clear();
      const q = document.getElementById('search').value.toLowerCase();
      let rows = rowsByViewMode().filter(item => matchesContext(item) && itemSearchText(item, currentViewMode).includes(q));
      if (sortState.key && sortState.direction !== 0) {{
        rows = [...rows].sort(compareTableItems);
      }}
      const displayedCount = currentViewMode === 'hybrid'
        ? splitHybrid(rows).length
        : currentViewMode === 'family'
          ? splitByFamily(rows).length
          : currentViewMode === 'variation'
            ? splitByMlbu(rows).length
            : rows.length;
      document.getElementById('tableTitle').textContent = `${{contextLabels[currentContext]}} - ${{viewLabels[currentViewMode]}} (${{displayedCount}})`;
      const renderedBodies = currentViewMode === 'hybrid'
        ? groupedHybridBodies(rows)
        : currentViewMode === 'family'
          ? groupedFamilyBodies(rows)
          : currentViewMode === 'variation'
            ? groupedVariationBodies(rows)
            : currentViewMode === 'mlb'
              ? groupedMlbBodies(rows)
              : currentViewMode === 'sku'
                ? groupedSkuBodies(rows)
                : `<tbody>${{rows.map(item => row(item)).join('')}}</tbody>`;
      document.getElementById('table').innerHTML = `<table class="ops-table">
        <colgroup><col style="width:72px"><col style="width:110px"><col style="width:300px"><col style="width:86px"><col style="width:190px"><col style="width:190px"><col style="width:120px"><col style="width:72px"><col style="width:72px"><col style="width:108px"><col style="width:190px"><col style="width:108px"><col style="width:96px"><col style="width:84px"><col style="width:78px"><col style="width:78px"><col style="width:90px"><col style="width:70px"></colgroup>
        <thead><tr><th>Imagem</th><th>${{sortable('SKU','sku')}}</th><th>${{sortable(currentViewMode === 'campaign' ? 'Resumo' : 'Anuncio','code')}}</th><th>ABC</th><th>Campanha Ads</th><th>Condicao/opcao de venda</th><th class="num">${{sortable('Preco','price')}}</th><th class="num">${{sortable('Pedidos','orders')}}</th><th class="num">${{sortable('Unidades','units')}}</th><th class="num">${{sortable('Receita','revenue')}}</th><th>Métricas 7d</th><th class="num">${{sortable('Receita ADS','adsRevenue')}}</th><th class="num">${{sortable('Invest.','investment')}}</th><th class="num">${{sortable('CPC','cpc')}}</th><th class="num">${{sortable('CTR','ctr')}}</th><th class="num">${{sortable('CVR','cvr')}}</th><th class="num">${{sortable('TACOS','tacos')}}</th><th class="num">${{sortable('ROAS','roas')}}</th></tr></thead>
        ${{renderedBodies}}</table>`;
      const helpText = document.getElementById('tableHelpText');
      const helpMeta = document.getElementById('tableHelpMeta');
      if (currentViewMode === 'campaign') {{
        helpText.textContent = 'A visao de campanha preserva o agrupamento e os calculos proprios de cada campanha; o agrupamento visual por produto nao altera esta camada.';
      }} else if (currentViewMode === 'hybrid') {{
        helpText.textContent = 'A visão Híbrida usa a melhor estrutura disponível sem ocultar anúncios: Família; sem família, Variação/MLBU; sem ambos, MLB; e SKU apenas como último recurso. A ordenação usa o total consolidado de cada bloco.';
      }} else if (currentViewMode === 'sku') {{
        helpText.textContent = 'A aba SKU mostra primeiro o SKU pai consolidado. Quando o SKU é só referência da última venda, o bloco fica isolado por MLB; vendas e unidades não são atribuídas à variação sem prova.';
      }} else if (currentViewMode === 'family') {{
        helpText.textContent = 'A visão Família mostra a família acima e seus MLBUs recolhidos. Use + / − para abrir ou recolher Família e MLBU; cada nível tem sua própria leitura consolidada.';
      }} else if (currentViewMode === 'variation') {{
        helpText.textContent = 'Cada Variação/MLBU aparece recolhida com seu resumo consolidado. Use + para ver os MLBs/condições e Ver leitura para avaliar o conjunto inteiro.';
      }} else {{
        helpText.textContent = 'A visão MLB consolida linhas do mesmo anúncio sem duplicar vendas. Cada linha original permanece no detalhe; a atribuição por campanha ou SKU só aparece quando comprovada.';
      }}
      helpMeta.textContent = `${{num(rows.length)}} registro(s) no filtro atual`;
      applyTableZoom();
      activateDailyCharts();
      activatePromotionPanels();
      document.querySelectorAll('[data-copy]').forEach(button => button.addEventListener('click', async () => {{
        const value = button.dataset.copy;
        try {{ await navigator.clipboard.writeText(value); }} catch (error) {{ const input = document.createElement('textarea'); input.value = value; document.body.appendChild(input); input.select(); document.execCommand('copy'); input.remove(); }}
      }}));
      document.querySelectorAll('[data-detail-toggle]').forEach(button => button.addEventListener('click', () => {{
        openDetailModal(button.dataset.detailToggle);
      }}));
      document.querySelectorAll('[data-hierarchy-toggle]').forEach(button => button.addEventListener('click', () => {{
        const key = button.dataset.hierarchyToggle;
        if (button.dataset.hierarchyKind === 'family') {{
          if (familyExpanded.has(key)) familyExpanded.delete(key); else familyExpanded.add(key);
        }} else if (button.dataset.hierarchyKind === 'sku') {{
          if (skuExpanded.has(key)) skuExpanded.delete(key); else skuExpanded.add(key);
        }} else {{
          if (mlbuExpanded.has(key)) mlbuExpanded.delete(key); else mlbuExpanded.add(key);
        }}
        renderTable();
      }}));
      document.querySelectorAll('[data-sort]').forEach(button => button.addEventListener('click', () => {{
        const key = button.dataset.sort;
        if (sortState.key !== key) sortState = {{ key, direction:1 }};
        else if (sortState.direction === 1) sortState = {{ key, direction:-1 }};
        else sortState = {{ key:null, direction:0 }};
        renderTable();
      }}));
    }}
    function renderOnlineBeta() {{
      const beta = DATA.onlineBeta || {{}};
      const summaryNode = document.getElementById('onlineBetaSummary');
      const statusNode = document.getElementById('onlineBetaStatus');
      const periodNode = document.getElementById('onlineBetaPeriod');
      const tableNode = document.getElementById('onlineBetaTable');
      if (!beta.enabled) {{
        summaryNode.innerHTML = '';
        periodNode.textContent = beta.integrityBlocked
          ? 'Leitura online bloqueada por integridade do snapshot.'
          : 'Online Beta indisponivel nesta analise.';
        statusNode.textContent = beta.integrityBlocked
          ? String(beta.integrityMessage || 'A cobertura online ainda nao foi comprovada; nenhum dado financeiro online foi exibido.')
          : 'Preencha o cliente ML no envio para habilitar a leitura online autenticada.';
        tableNode.innerHTML = '';
        return;
      }}
      const periodMatch = !!beta.periodMatch;
  const requested = beta.requestedPeriod || DATA.meta?.onlineMode?.onlinePeriod || {{}};
  const apiPeriod = beta.apiPeriod || DATA.meta?.period || {{}};
  const periodText = `Solicitado: ${{requested.dateFrom || '-'}} a ${{requested.dateTo || '-'}} | Cache/API: ${{apiPeriod.dateFrom || '-'}} a ${{apiPeriod.dateTo || '-'}}`;
  const snapshot = beta.snapshot || DATA.meta?.onlineMode?.snapshot || {{}};
  const snapshotAgeSeconds = Number(snapshot.snapshotAgeSeconds);
  const snapshotAge = Number.isFinite(snapshotAgeSeconds)
    ? ` (${{Math.max(0, Math.floor(snapshotAgeSeconds / 60))}} min de idade)`
    : '';
  const snapshotText = `Solicitado em: ${{snapshot.requestedAt || '-'}} | Snapshot utilizado: ${{snapshot.snapshotAt || '-'}}${{snapshotAge}}`;
  periodNode.textContent = `${{periodText}} | ${{snapshotText}}`;
      const summary = beta.summary || {{}};
      summaryNode.innerHTML = [
        ['Cliente', beta.client || '-', ''],
        ['Advertiser', beta.advertiserId || '-', ''],
        ['Itens OK', num(summary.matchedItems || 0), 'good'],
        ['Itens divergentes', num((summary.divergentItems || 0) + (summary.missingItems || 0)), (summary.divergentItems || summary.missingItems) ? 'danger' : 'good'],
      ].map(([label, value, cls]) => `<div class="card kpi ${{cls}}"><small>${{label}}</small><strong>${{value}}</strong></div>`).join('');
      const cacheSummary = beta.cacheSummary || {{}};
      const warning = requested.warning ? `<span class="status-warn">${{safe(requested.warning)}}</span><br>` : '';
      statusNode.innerHTML = `
        <span class="${{periodMatch ? 'status-ok' : 'status-warn'}}">${{periodMatch ? 'Periodo solicitado aplicado ao cache online.' : 'O cache retornou outro intervalo; leitura deve ser conferida.'}}</span><br>
        ${{warning}}
    Fonte: ${{safe(snapshot.snapshotSource || 'cache online')}} | Frequência prevista: ${{safe(snapshot.snapshotCadence || '-')}}<br>
    Cache online: ${{safe(cacheSummary.updatedAt || '-')}} | Ads online: ${{num(cacheSummary.adsItems || 0)}} linhas | Vendas online em cache: ${{num(cacheSummary.salesItems || 0)}} itens.
      `;
      const rows = (beta.items || []).map(item => `
        <tr>
          <td><span class="code">${{safe(item.code)}}</span><div class="muted">${{safe(item.sku || '')}}</div></td>
          <td>${{safe(item.xlsxCampaign || '-')}}<div class="muted">API campanha: ${{safe(item.apiCampaign || '-')}}</div></td>
          <td class="num">${{brl(item.xlsxAdsRevenue || 0)}}<div class="muted">dir ${{brl(item.xlsxDirectRevenue || 0)}} | ind ${{brl(item.xlsxIndirectRevenue || 0)}}</div></td>
          <td class="num">${{brl(item.apiAdsRevenue || 0)}}<div class="muted">dir ${{brl(item.apiDirectRevenue || 0)}} | ind ${{brl(item.apiIndirectRevenue || 0)}}</div></td>
          <td class="num">${{brl(item.xlsxInvestment || 0)}}</td>
          <td class="num">${{brl(item.apiInvestment || 0)}}</td>
          <td class="num">${{num(item.xlsxClicks || 0)}}</td>
          <td class="num">${{num(item.apiClicks || 0)}}</td>
          <td class="num">${{brl(item.revenueDelta || 0)}}</td>
          <td><span class="${{item.status === 'OK' ? 'status-ok' : (item.status === 'Divergente' ? 'status-bad' : 'status-warn')}}">${{safe(item.status)}}</span></td>
        </tr>
      `).join('');
      tableNode.innerHTML = `
        <table class="ops-table">
          <colgroup>
            <col style="width:150px"><col style="width:260px"><col style="width:150px"><col style="width:150px"><col style="width:110px"><col style="width:110px"><col style="width:90px"><col style="width:90px"><col style="width:110px"><col style="width:120px">
          </colgroup>
          <thead><tr>
            <th>MLB</th><th>Campanha</th><th class="num">XLSX receita ADS</th><th class="num">API receita ADS</th><th class="num">XLSX invest.</th><th class="num">API invest.</th><th class="num">XLSX cliques</th><th class="num">API cliques</th><th class="num">Delta receita</th><th>Status</th>
          </tr></thead>
          <tbody>${{rows || '<tr><td colspan="10">Nenhum item reconciliado nesta analise.</td></tr>'}}</tbody>
        </table>
      `;
    }}
    document.querySelectorAll('button[data-tab]').forEach(button => {{
      button.addEventListener('click', () => {{
        document.querySelectorAll('button[data-tab]').forEach(b => b.classList.remove('active'));
        button.classList.add('active');
        current = button.dataset.tab;
        sortState = defaultTableSort();
        renderTable();
      }});
    }});
    document.querySelectorAll('button[data-view]').forEach(button => {{
      button.addEventListener('click', () => {{
        document.querySelectorAll('button[data-view]').forEach(b => b.classList.remove('active'));
        document.querySelectorAll('.view').forEach(view => view.classList.remove('active'));
        button.classList.add('active');
        document.getElementById(`view-${{button.dataset.view}}`).classList.add('active');
        try {{ localStorage.setItem('dashboardAdsActiveView', button.dataset.view); }} catch (error) {{}}
        if (button.dataset.view === 'finance') loadFinanceProfile();
        if (button.dataset.view === 'promotions') loadPromotionCampaignCatalog();
      }});
    }});
    document.getElementById('financeSkuSearch').addEventListener('input', renderFinanceRows);
    document.getElementById('financeSelectAll').addEventListener('change', event => {{
      visibleFinanceItems().forEach(item => {{
        const sku = String(item.sku || '').trim();
        if (!sku) return;
        if (event.target.checked) selectedFinanceSkus.add(sku); else selectedFinanceSkus.delete(sku);
      }});
      renderFinanceRows();
    }});
    document.getElementById('financeBulkEdit').addEventListener('click', () => openFinanceSkuModal([...selectedFinanceSkus].sort((a, b) => a.localeCompare(b, 'pt-BR'))));
    document.getElementById('financeSkuRows').addEventListener('change', event => {{
      const checkbox = event.target.closest('[data-finance-select]');
      if (!checkbox) return;
      if (checkbox.checked) selectedFinanceSkus.add(checkbox.dataset.financeSelect); else selectedFinanceSkus.delete(checkbox.dataset.financeSelect);
      syncFinanceBulkControls();
    }});
    document.getElementById('financeSkuRows').addEventListener('click', event => {{
      const button = event.target.closest('[data-finance-edit]');
      if (button) openFinanceSkuModal(button.dataset.financeEdit);
    }});
    document.getElementById('financeSkuModalClose').addEventListener('click', closeFinanceSkuModal);
    document.getElementById('financeSkuModalCancel').addEventListener('click', closeFinanceSkuModal);
    document.getElementById('financeSkuModalSave').addEventListener('click', saveFinanceSku);
    ['input','change'].forEach(type => document.getElementById('financeSkuModal').addEventListener(type, event => {{
      const node = event.target;
      if (!activeFinanceBulk || !(node.id?.startsWith('skuFiscal') || node.id === 'skuPromotionMinimumMargin')) return;
      if (String(node.value).trim() && node.value !== '__unchanged__') activeFinanceDirty.add(node.id);
      else activeFinanceDirty.delete(node.id);
    }}));
    document.getElementById('financeSkuModal').addEventListener('click', event => {{ if (event.target.id === 'financeSkuModal') closeFinanceSkuModal(); }});
    document.getElementById('skuFiscalTaxRegime').addEventListener('change', () => {{ syncSkuFiscalVisibility(); syncSkuFiscalAutomaticFields(); }});
    ['skuFiscalCalculationMode','skuFiscalOrigin','skuFiscalOriginState','skuFiscalDestinationState'].forEach(id => {{
      document.getElementById(id).addEventListener('change', syncSkuFiscalAutomaticFields);
    }});
    document.getElementById('promotionMarginTarget').addEventListener('input', event => {{
      const value = Number(event.target.value);
      promotionMarginTarget = Number.isFinite(value) ? Math.max(0, Math.min(100, value)) : 15;
      if (promotionGuideItem) renderPromotionGuide();
    }});
    document.getElementById('promotionAccountScan').addEventListener('click', scanPromotionAccount);
    document.getElementById('promotionAccountScanCancel').addEventListener('click', () => {{ promotionAccountScanCancelled = true; }});
    document.getElementById('promotionGuideForm').addEventListener('submit', event => {{
      event.preventDefault();
      const raw = document.getElementById('promotionGuideMlb').value;
      const target = document.getElementById('promotionGuideResult');
      const resolved = resolvePromotionGuideItem(raw, allItems);
      if (resolved.error) {{
        target.innerHTML = `<p class="promotion-error">${{safe(resolved.error)}}</p>`;
        return;
      }}
      promotionGuideItem = resolved.item;
      const key = promotionGuideItem.detailScope ? promotionScopeKey(promotionGuideItem) : promotionGuideItem.code;
      promotionState.set(key, {{}});
      renderPromotionGuide();
      target.querySelector('[data-promo-load-scope], [data-promo-load]')?.click();
    }});
    document.getElementById('promotionAccountCampaigns').addEventListener('click', event => {{
      const retry = event.target.closest('[data-promo-catalog-retry]');
      if (retry) {{ loadPromotionCampaignCatalog(true); return; }}
      const campaign = event.target.closest('[data-account-promotion-id]');
      if (campaign) openPromotionAccountCampaign(campaign);
    }});
    document.getElementById('promotionAuditLoad').addEventListener('click', loadPromotionAudit);
    document.getElementById('contextSelect').addEventListener('change', event => {{
      currentContext = event.target.value;
      sortState = defaultTableSort();
      renderTable();
    }});
    document.querySelectorAll('#viewMode button[data-view-mode]').forEach(button => {{
      button.addEventListener('click', () => {{
        document.querySelectorAll('#viewMode button[data-view-mode]').forEach(item => item.classList.remove('active'));
        button.classList.add('active');
        currentViewMode = button.dataset.viewMode;
        closeDetailModal();
        familyExpanded.clear();
        mlbuExpanded.clear();
        skuExpanded.clear();
        sortState = defaultTableSort();
        renderTable();
      }});
    }});
    document.querySelectorAll('button[data-abc-mode]').forEach(button => {{
      button.addEventListener('click', () => {{
        document.querySelectorAll('button[data-abc-mode]').forEach(b => b.classList.remove('active'));
        button.classList.add('active');
        abcMode = button.dataset.abcMode;
        renderAbc();
      }});
    }});
    document.querySelectorAll('button[data-abc-metric]').forEach(button => {{
      button.addEventListener('click', () => {{
        document.querySelectorAll('button[data-abc-metric]').forEach(b => b.classList.remove('active'));
        button.classList.add('active');
        abcMetric = button.dataset.abcMetric;
        renderAbc();
      }});
    }});
    document.querySelectorAll('button[data-abc-direction]').forEach(button => {{
      button.addEventListener('click', () => {{
        document.querySelectorAll('button[data-abc-direction]').forEach(b => b.classList.remove('active'));
        button.classList.add('active');
        abcDirection = button.dataset.abcDirection;
        renderAbc();
      }});
    }});
    document.getElementById('exportSales').addEventListener('click', exportSalesExcel);
    document.getElementById('downloadHtml').addEventListener('click', downloadDashboardHtml);
    document.getElementById('tableZoomOut').addEventListener('click', () => stepTableZoom(-1));
    document.getElementById('tableZoomIn').addEventListener('click', () => stepTableZoom(1));
    document.getElementById('tableZoomFit').addEventListener('click', fitTableToWidth);
    document.getElementById('tableZoomReset').addEventListener('click', () => setTableZoom(1));
    document.getElementById('tableTop').addEventListener('click', () => window.scrollTo({{ top:0, behavior:'smooth' }}));
    document.getElementById('search').addEventListener('input', renderTable);
    document.getElementById('abcSearch').addEventListener('input', renderAbc);
    document.getElementById('detailModalClose').addEventListener('click', closeDetailModal);
    document.getElementById('detailModal').addEventListener('click', event => {{
      if (event.target.id === 'detailModal') closeDetailModal();
    }});
    document.addEventListener('keydown', event => {{
      if (event.key === 'Escape' && activeDetailKey) closeDetailModal();
    }});
    document.addEventListener('listing-observation-updated', event => {{
      const update = row => {{
        if (row.code === event.detail.code) window.ListingStock.applyIdentity(row,event.detail.observation);
        (row.children || []).forEach(update);
      }};
      for (const key of ['items','skuAds','campaignAds']) (DATA[key] || []).forEach(update);
      renderTable();
    }});
    renderKpis(); activateAccountDailyChart(); renderAbc(); renderAlerts(); renderTable(); renderOnlineBeta(); loadFinanceProfile(); loadPromotionBulkJobs();
    try {{
      const savedView = localStorage.getItem('dashboardAdsActiveView');
      const savedButton = savedView ? document.querySelector(`button[data-view="${{savedView}}"]`) : null;
      if (savedButton) savedButton.click();
    }} catch (error) {{}}
  </script>
</body>
</html>"""


if __name__ == "__main__":
    print("Use abrir_dashboard_ads_ml_corrigido.bat para iniciar o app atualizado em http://127.0.0.1:4182")
