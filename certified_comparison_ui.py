"""Read-only browser observer. It never starts collection or repairs."""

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
