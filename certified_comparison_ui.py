"""Read-only browser observer. It never starts collection or repairs."""

import json


def consolidated_watch(selection, mode):
    """Observe one authenticated account set, never independent cutoffs."""
    config = json.dumps({"selection": selection, "mode": mode}, separators=(",", ":")).replace("<", "\\u003c")
    return ('<script type="application/json" id="certified-consolidated-selection">' + config
            + '</script><script data-certified-consolidated-watch>' + CONSOLIDATED_WATCH_JS + '</script>')


CONSOLIDATED_WATCH_JS = r"""(() => {
  const config = JSON.parse(document.getElementById('certified-consolidated-selection').textContent);
  const current = config.selection, accounts = Object.keys(current.accounts).sort();
  const query = new URLSearchParams({period: config.mode});
  accounts.forEach(id => query.append('account_id', id));
  let stopped = false;
  const schedule = () => { if (!stopped) setTimeout(check, 60000); };
  async function check() {
    if (stopped) return;
    if (document.visibilityState === 'hidden') { schedule(); return; }
    const notice = document.querySelector('[data-certification-status]');
    const controller = new AbortController(), timer = setTimeout(() => controller.abort(), 30000);
    try {
      const response = await fetch('/online/consolidado/comparison-readiness?' + query, {
        credentials:'same-origin', cache:'no-store', signal:controller.signal, headers:{Accept:'application/json'}
      });
      if (response.status === 401 || response.status === 403) {
        stopped = true;
        if (notice) notice.textContent = 'Sessão encerrada. Entre novamente para verificar a atualização.';
        return;
      }
      const payload = await response.json();
      const nextAccounts = Object.keys(payload.accounts || {}).sort();
      if (response.ok && payload.ok === true && payload.read_only === true && payload.financial_values_included === false
          && payload.served_certified === true && nextAccounts.join(',') === accounts.join(',')
          && nextAccounts.every(id => payload.accounts[id].served?.primary?.date_to === payload.served?.primary?.date_to)
          && payload.served?.primary?.date_to > current.served.primary.date_to) {
        stopped = true;
        window.location.reload();
        return;
      }
      if (notice && (!response.ok || !payload.served_certified || payload.state === 'failure'))
        notice.textContent = 'Falha ao verificar atualização. Mantendo a última visão certificada.';
    } catch (_) {
      if (notice) notice.textContent = 'Falha ao verificar atualização. Mantendo a última visão certificada.';
    } finally { clearTimeout(timer); }
    schedule();
  }
  schedule();
})();
"""

CERTIFIED_COMPARISON_WATCH_JS = r"""(() => {
  const current = DATA.meta?.certifiedComparison;
  const mode = DATA.meta?.onlineMode?.onlinePeriod?.mode;
  if (!current?.served_certified || !['7d','15d','30d'].includes(mode) || DATA.meta?.demoMode?.enabled) return;
  let stopped = false;
  const notice = () => document.querySelector('[data-certification-status]');
  const schedule = () => { if (!stopped) setTimeout(check, 60000); };
  async function check() {
    if (stopped) return;
    if (document.visibilityState === 'hidden') { schedule(); return; }
    try {
      const response = await fetch('/online/comparison-readiness?period=' + encodeURIComponent(mode), {
        credentials:'same-origin', cache:'no-store', headers:{Accept:'application/json'}
      });
      if (response.status === 401 || response.status === 403) {
        stopped = true;
        if (notice()) notice().textContent = 'Sessão encerrada. Entre novamente para verificar a atualização.';
        return;
      }
      const payload = await response.json();
      if (payload.served_certified === true && payload.served?.publication_id !== current.served.publication_id
          && payload.served?.primary?.date_to > current.served.primary.date_to) {
        stopped = true;
        window.location.reload();
        return;
      }
      if (notice()) notice().textContent = payload.warning || (payload.state === 'failure'
        ? 'Falha ao verificar atualização. Mantendo a última visão certificada.' : 'Dados certificados preservados.');
    } catch (_) {
      if (notice()) notice().textContent = 'Falha ao verificar atualização. Mantendo a última visão certificada.';
    }
    schedule();
  }
  schedule();
})();
"""
