"""Admin-only presentation of an authenticated, non-destructive proposal."""

from html import escape
from pathlib import PurePosixPath
import re

import templates


def _path(value):
    if value is None:
        return "Indisponível"
    if (not isinstance(value, str) or not value or len(value) > 2048 or "\\" in value or ":" in value
            or "\x00" in value or PurePosixPath(value).is_absolute() or ".." in PurePosixPath(value).parts
            or value != PurePosixPath(value).as_posix()
            or not (value in {"agente.db", "agente.db-wal", "agente.db-shm", "dash-ads-cache"}
                    or value.startswith("dash-ads-cache/"))):
        raise ValueError("invalid_preview_path")
    return escape(value)


def render(label, client, payload):
    if (payload.get("ok") is not True or payload.get("read_only") is not True
            or payload.get("deletion_enabled") is not False or payload.get("client_id") != client
            or payload.get("policy_id") != "dash-ads-preserve-evidence-preview-v1"
            or not re.fullmatch(r"[0-9a-f]{64}", str(payload.get("proposal_id") or ""))
            or not isinstance(payload.get("items"), list) or len(payload["items"]) > 200
            or type(payload.get("scan_complete")) is not bool or type(payload.get("content_checks_complete")) is not bool):
        raise ValueError("invalid_retention_preview")
    reasons = {"stale_atomic_duplicate": "Temporário antigo idêntico a arquivo preservado",
               "canonical_sql": "SQL canônico", "canonical_cache_or_receipt": "Cache canônico ou recibo",
               "protected_subtree": "Subárvore protegida; tamanho não medido",
               "inventory_directory": "Diretório de inventário", "unique_or_unproven_artifact": "Único ou sem prova",
               "recent_or_current_process_temporary": "Recente ou do processo atual", "shared_inode": "Inode compartilhado",
               "symlink_or_reparse_point": "Link ou junction protegido", "artifact_changed": "Arquivo mudou durante a leitura"}
    rows, selected_count, selected_bytes = [], 0, 0
    for item in payload["items"]:
        if not isinstance(item, dict) or item.get("classification") not in {"candidate", "protected"}:
            raise ValueError("invalid_preview_item")
        size = item.get("size_bytes")
        if size is not None and (type(size) is not int or size < 0):
            raise ValueError("invalid_preview_size")
        selected = item.get("selected_for_proposal", False)
        if type(selected) is not bool or (selected and item["classification"] != "candidate"):
            raise ValueError("invalid_preview_selection")
        evidence = ""
        if item["classification"] == "candidate":
            checksum = item.get("sha256")
            if (size is None or not isinstance(checksum, str) or not re.fullmatch(r"[0-9a-f]{64}", checksum)
                    or not isinstance(item.get("source_path"), str) or not isinstance(item.get("path"), str)
                    or item.get("reason") != "stale_atomic_duplicate"):
                raise ValueError("invalid_preview_evidence")
            target, source = PurePosixPath(item["path"]), PurePosixPath(item["source_path"])
            if (source.name not in {"ads_latest.json", "sales_by_item.json", "campaigns_latest.json", "latest.json", "status.json"}
                    or target.parent != source.parent
                    or not (source.parent == PurePosixPath("dash-ads-cache")
                            or (source.parent.parent == PurePosixPath("dash-ads-cache/periods")
                                and re.fullmatch(r"\d{4}-\d{2}-\d{2}__\d{4}-\d{2}-\d{2}", source.parent.name)))
                    or not re.fullmatch(r"\." + re.escape(source.name) + r"\.\d+\.\d+\.tmp", target.name)):
                raise ValueError("candidate_outside_owned_temporary_scope")
            evidence = '<br><small>Fonte preservada: {}<br>SHA256: {}</small>'.format(_path(item.get("source_path")), checksum)
        if selected:
            selected_count += 1
            selected_bytes += size
        rows.append('<tr><td>{}{}</td><td>{}</td><td>{}</td><td>{}</td></tr>'.format(
            _path(item.get("path")), evidence, "N/D" if size is None else f"{size} bytes",
            "Candidato — exige aprovação" if selected else "Protegido ou fora da proposta",
            reasons.get(item.get("reason"), "Sem comprovação suficiente")))
    if (type(payload.get("proposed_count")) is not int or payload["proposed_count"] != selected_count
            or type(payload.get("proposed_logical_bytes")) is not int or payload["proposed_logical_bytes"] != selected_bytes
            or selected_count > 100 or selected_bytes > 512 * 1024 * 1024):
        raise ValueError("invalid_preview_totals")
    partial = not payload["scan_complete"] or not payload["content_checks_complete"]
    body = '<h1>Prévia de retenção</h1><p>{}</p>'.format(escape(str(label)))
    body += '<div class="alert">Nenhum arquivo foi excluído. Esta tela não permite remoção.</div>'
    if partial:
        body += '<div class="alert err">Inventário parcial: há limites ou verificações não concluídas.</div>'
    body += '<p>Proposta: {} arquivo(s), {} bytes lógicos. Não é promessa de espaço físico recuperado.</p>'.format(selected_count, selected_bytes)
    body += '<p>Subárvores protegidas não são expandidas. Tamanho total do escopo: não medido. Qualquer remoção futura exige nova verificação e aprovação específica.</p>'
    body += '<p><small>Proposta: {}</small></p><div style="overflow:auto"><table><thead><tr><th>Caminho</th><th>Tamanho</th><th>Estado</th><th>Motivo</th></tr></thead><tbody>{}</tbody></table></div>'.format(payload["proposal_id"], "".join(rows))
    body += '<p><a href="/admin">Voltar ao Admin</a></p>'
    return templates._layout("Prévia de retenção", body, '<style>main{max-width:1200px}td{overflow-wrap:anywhere;max-width:600px}</style>')
