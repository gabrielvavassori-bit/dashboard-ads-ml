"""
Templates HTML (apenas strings). Mantemos o mesmo visual usado no app original.
"""
import html as _html
from signup_contact import PHONE_INPUT_JS

BRAND = "Un Clic Marketplace"
APP_NAME = "Dashboard ADS Mercado Livre"


def _layout(title: str, body: str, extra_head: str = "") -> str:
    return f"""<!doctype html>
<html lang="pt-BR">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{_html.escape(title)} - {BRAND}</title>
  <style>
    * {{ box-sizing: border-box; }}
    body {{ margin:0; background:#f5f7fb; color:#101828; font:15px/1.45 Arial,sans-serif; }}
    main {{ max-width:560px; margin:60px auto; background:#fff; border:1px solid #d9e1ec;
            border-radius:14px; padding:32px; box-shadow:0 8px 24px rgba(16,24,40,.07); }}
    h1 {{ margin:0 0 8px; font-size:24px; }}
    .brand {{ color:#667085; font-size:12px; font-weight:800; text-transform:uppercase;
              letter-spacing:.04em; margin-bottom:18px; }}
    p  {{ color:#475467; margin:0 0 16px; }}
    label {{ display:block; font-weight:700; margin:16px 0 6px; font-size:14px; }}
    input[type=email], input[type=password], input[type=text], input[type=tel] {{
      width:100%; padding:12px 14px; border:1px solid #cfd6e4; border-radius:10px;
      font-size:15px; background:#fff;
    }}
    input:focus {{ outline:2px solid #1e5fbf; border-color:#1e5fbf; }}
    button {{ margin-top:22px; padding:13px 18px; border:0; border-radius:10px;
              background:#102033; color:#fff; font-weight:800; cursor:pointer; width:100%;
              font-size:15px; }}
    button:hover {{ background:#1b3354; }}
    .alert {{ padding:12px 14px; border-radius:10px; margin-bottom:16px; font-size:14px; }}
    .alert.err {{ background:#fde8e8; color:#9b1c1c; border:1px solid #f3c4c4; }}
    .alert.ok  {{ background:#e8f5e9; color:#1b5e20; border:1px solid #c8e6c9; }}
    .hint {{ font-size:13px; color:#667085; margin-top:6px; }}
    a {{ color:#1e5fbf; text-decoration:none; }}
    a:hover {{ text-decoration:underline; }}
    .footer {{ text-align:center; color:#667085; font-size:12px; margin-top:20px; }}
    table {{ width:100%; border-collapse:collapse; font-size:14px; }}
    th, td {{ padding:10px 12px; border-bottom:1px solid #eaecf0; text-align:left; }}
    th {{ background:#f5f7fb; font-weight:700; }}
    .pill {{ display:inline-block; padding:3px 10px; border-radius:999px; font-size:12px; font-weight:700; }}
    .pill.active {{ background:#e6f4ea; color:#1b5e20; }}
    .pill.suspended {{ background:#fff4e5; color:#974b00; }}
    .pill.expired, .pill.refunded {{ background:#fde8e8; color:#9b1c1c; }}
    .pill.pending {{ background:#eef2ff; color:#1e3a8a; }}
    .row-actions form {{ display:inline-block; margin-right:6px; }}
    .row-actions button {{ width:auto; padding:6px 10px; font-size:12px; margin:0;
                            background:#e8eef7; color:#102033; }}
    .row-actions button.danger {{ background:#fde8e8; color:#9b1c1c; }}
  </style>
  {extra_head}
</head>
<body>
<main>
  <div class="brand">{BRAND} · {APP_NAME}</div>
  {body}
  <div class="footer">© {BRAND}</div>
</main>
</body>
</html>"""


def render_login(error: str = "", info: str = "", email: str = "", return_to: str = "") -> str:
    err_html = f'<div class="alert err">{_html.escape(error)}</div>' if error else ""
    info_html = f'<div class="alert ok">{_html.escape(info)}</div>' if info else ""
    body = f"""
    <h1>Entrar</h1>
    <p>Acesse com seu email e senha.</p>
    {err_html}{info_html}
    <form method="post" action="/login">
      <input type="hidden" name="return_to" value="{_html.escape(return_to)}">
      <label>Email</label>
      <input type="email" name="email" required value="{_html.escape(email)}" autocomplete="email">
      <label>Senha</label>
      <input type="password" name="password" required autocomplete="current-password">
      <button type="submit">Entrar</button>
    </form>
    <p class="hint" style="margin-top:18px">
      Nao tem conta? <a href="/cadastro">Criar conta gratuita para o modo offline</a><br>
      Comprou pela Eduzz e ainda nao criou senha? <a href="/cadastrar">Solicite um link</a><br>
      Esqueceu a senha? <a href="/cadastrar">Solicite um link para redefini-la</a>.
    </p>
    """
    return _layout("Entrar", body)


def render_register(error: str = "", email: str = "", info: str = "") -> str:
    err_html = f'<div class="alert err">{_html.escape(error)}</div>' if error else ""
    info_html = f'<div class="alert ok">{_html.escape(info)}</div>' if info else ""
    body = f"""
    <h1>Criar ou redefinir senha</h1>
    <p>Enviaremos um link de uso unico ao email cadastrado. Conhecer o endereco nao permite criar uma senha.</p>
    {err_html}{info_html}
    <form method="post" action="/cadastrar">
      <label>Email da compra</label>
      <input type="email" name="email" required value="{_html.escape(email)}" autocomplete="email">
      <button type="submit">Enviar link</button>
    </form>
    <p class="hint" style="margin-top:18px"><a href="/login">Voltar para entrar</a></p>
    """
    return _layout("Cadastrar", body)


def render_self_signup(error: str = "", name: str = "", email: str = "", info: str = "",
                       phone: str = "", cnpj: str = "") -> str:
    err_html = f'<div class="alert err">{_html.escape(error)}</div>' if error else ""
    info_html = f'<div class="alert ok">{_html.escape(info)}</div>' if info else ""
    body = f"""
    <h1>Criar conta gratuita</h1>
    <p>Confirme seu e-mail para criar uma senha e usar o modo offline. Este cadastro nao libera dados online nem vincula uma conta Mercado Livre.</p>
    {err_html}{info_html}
    <form method="post" action="/cadastro">
      <label>Nome</label><input type="text" name="name" required maxlength="100" value="{_html.escape(name, quote=True)}" autocomplete="name">
      <label>Email</label><input type="email" name="email" required maxlength="254" value="{_html.escape(email, quote=True)}" autocomplete="email">
      <label for="signup-phone">Telefone (opcional)</label><input id="signup-phone" type="tel" name="phone" maxlength="32" value="{_html.escape(phone, quote=True)}" autocomplete="tel-national" inputmode="numeric" placeholder="(12) 99999-9999" aria-describedby="signup-phone-hint">
      <p class="hint" id="signup-phone-hint">Digite o DDD e o numero, sem +55. Se colar um telefone brasileiro com +55, ajustamos automaticamente. Pode deixar vazio.</p>
      <label for="signup-cnpj">CNPJ (opcional)</label><input id="signup-cnpj" type="text" name="cnpj" maxlength="18" value="{_html.escape(cnpj, quote=True)}" autocapitalize="characters" aria-describedby="signup-cnpj-hint">
      <p class="hint" id="signup-cnpj-hint">Nao tem CNPJ? Deixe vazio. Ele nao e necessario para criar sua conta.</p>
      <p class="hint">Telefone e CNPJ sao opcionais. Use o mesmo e-mail caso assine pela Eduzz depois.</p>
      <button type="submit">Enviar link de confirmacao</button>
    </form>
    <script>{PHONE_INPUT_JS}</script>
    <p class="hint" style="margin-top:18px"><a href="/login">Ja tenho conta</a></p>
    """
    return _layout("Criar conta gratuita", body)


def render_self_signup_activation(token: str, valid: bool, error: str = "") -> str:
    if not valid:
        return _layout("Ativar conta", '<h1>Link invalido ou expirado</h1><p>Solicite outro link em <a href="/cadastro">Criar conta gratuita</a>.</p>')
    err_html = f'<div class="alert err">{_html.escape(error)}</div>' if error else ""
    body = f"""
    <h1>Confirmar cadastro</h1>{err_html}
    <form method="post" action="/ativar-conta">
      <input type="hidden" name="token" value="{_html.escape(token, quote=True)}">
      <label>Senha</label><input type="password" name="password" required minlength="6" autocomplete="new-password">
      <label>Confirme a senha</label><input type="password" name="password2" required minlength="6" autocomplete="new-password">
      <button type="submit">Definir senha e ativar conta</button>
    </form>"""
    return _layout("Ativar conta", body)


def render_password_reset(token: str, valid: bool, error: str = "") -> str:
    if not valid:
        return _layout("Redefinir senha", '<h1>Link invalido ou expirado</h1><p>Solicite outro link na <a href="/cadastrar">pagina de acesso</a>.</p>')
    err_html = f'<div class="alert err">{_html.escape(error)}</div>' if error else ""
    body = f"""
    <h1>Redefinir senha</h1>{err_html}
    <form method="post" action="/redefinir-senha">
      <input type="hidden" name="token" value="{_html.escape(token, quote=True)}">
      <label>Nova senha</label><input type="password" name="password" required minlength="6" autocomplete="new-password">
      <label>Confirme a senha</label><input type="password" name="password2" required minlength="6" autocomplete="new-password">
      <button type="submit">Salvar nova senha</button>
    </form>"""
    return _layout("Redefinir senha", body)


def render_ml_account_selector(user_name: str, accounts, selected_account_id=None, return_to: str = "/", slot_limit: int = 1) -> str:
    import time
    by_slot = {int(account["slot_number"]): account for account in accounts}
    active_count = len(accounts)
    cards = []
    for slot_number in range(1, int(slot_limit or 1) + 1):
        account = by_slot.get(slot_number)
        if not account:
            cards.append(f"""
            <div style="border:1px dashed #98a2b3;border-radius:12px;padding:16px;margin-top:12px">
              <div style="font-weight:800">Slot {slot_number}: livre</div>
              <div class="hint">Vincule uma conta Mercado Livre por OAuth.</div>
              <a href="/ml-link/start?slot={slot_number}&amp;return_to={_html.escape(return_to, quote=True)}"
                 style="display:inline-block;margin-top:12px;padding:11px 14px;border-radius:10px;background:#102033;color:#fff;font-weight:800">Vincular conta</a>
            </div>""")
            continue
        label = account["official_store"] or account["nickname"] or account["client_id"]
        selected = int(selected_account_id or 0) == int(account["id"])
        locked_until = int(account["replacement_locked_until"] or 0)
        replacement_html = (
            f'<div class="hint">Substituicao bloqueada ate {time.strftime("%d/%m/%Y", time.localtime(locked_until))}.</div>'
            if locked_until > int(time.time()) else
            f'<a href="/ml-link/start?slot={slot_number}&amp;mode=reconnect&amp;return_to={_html.escape(return_to, quote=True)}" style="font-size:13px">Reconectar esta conta via OAuth</a>'
        )
        cards.append(f"""
        <form method="post" action="/contas/select" style="border:1px solid {'#1e5fbf' if selected else '#d9e1ec'};border-radius:12px;padding:16px;margin-top:12px">
          <input type="hidden" name="account_id" value="{int(account['id'])}">
          <input type="hidden" name="return_to" value="{_html.escape(return_to)}">
          <div style="font-weight:800">Slot {int(account['slot_number'])}: {_html.escape(label)}</div>
          <div class="hint">Conta: {_html.escape(account['client_id'])}</div>
          <button type="submit">{'Conta selecionada' if selected else 'Usar esta conta'}</button>
        </form>""")
        cards.append(replacement_html)
    body = f"""
    <h1>Gerenciar contas Mercado Livre</h1>
    <div class="alert ok"><b>{active_count} de {int(slot_limit or 1)} contas ativas</b></div>
    <p>Vincule e escolha a conta que sera usada pelo Dashboard Ads e pela Inteligencia de Vendas.</p>
    <div class="hint">Cada slot pode ser substituido uma vez a cada 30 dias. A trava comeca somente depois que o novo OAuth for concluido com sucesso.</div>
    <div class="hint">Usuario: {_html.escape(user_name)}</div>
    {'<p><a href="/online/consolidado" style="display:inline-block;padding:11px 14px;border-radius:10px;background:#102033;color:#fff;font-weight:800">Abrir visão consolidada</a></p>' if active_count > 1 else ''}
    {''.join(cards)}
    <p style="margin-top:18px"><a href="/">Voltar ao painel</a></p>
    """
    return _layout("Selecionar conta", body)


def render_app_shell(user_name: str, version: str, error: str = "", linked_client_name: str = "", sales_enabled: bool = True, account_count: int = 0, offline_only: bool = False) -> str:
    """Tela principal apos login - formulario de upload dos arquivos."""
    err_html = f'<div class="alert err">{_html.escape(error)}</div>' if error else ""
    extra_css = """
    main { max-width: 840px; }
    .topbar { display:flex; justify-content:space-between; align-items:center; margin-bottom:18px; }
    .topbar small { color:#667085; }
    .upload { border:1px dashed #98a2b3; border-radius:10px; padding:14px; background:#f8fafc; }
    .box { background:#f0f4f8; border:1px solid #d9e1ec; border-radius:10px; padding:14px; margin-top:18px; font-size:14px; color:#344054;}
    .modebar { display:grid; grid-template-columns:1fr 1fr; gap:12px; margin:18px 0 12px; }
    .mode-card { border:1px solid #d9e1ec; border-radius:12px; padding:16px; background:#fff; }
    .mode-card h3 { margin:0 0 8px; font-size:16px; }
    .mode-card p { margin:0 0 12px; font-size:14px; color:#475467; }
    .mode-card a { display:inline-block; padding:11px 14px; border-radius:10px; font-weight:800; text-decoration:none; }
    .mode-card a.primary { background:#102033; color:#fff; }
    .mode-card a.secondary { background:#eef2ff; color:#1e3a8a; }
    """
    extra_head = f"<style>{extra_css}</style>"
    linked_html = (
        f'<div class="alert ok">Conta Mercado Livre vinculada: <b>{_html.escape(linked_client_name)}</b>. '
        f'Voce ja pode abrir o modo online. '
        f'<a href="/contas">Trocar conta</a></div>'
        if linked_client_name else
        ('<div class="alert err">Escolha uma das contas vinculadas antes de abrir os relatorios. <a href="/contas">Selecionar conta</a></div>'
         if account_count else
         '<div class="hint" style="margin-bottom:8px">Se sua conta ainda nao estiver vinculada, o modo online vai abrir a ativacao automaticamente.</div>')
    )
    sales_card = (
        '<a class="secondary" href="/inteligencia-vendas">Abrir Inteligencia de Vendas</a>'
        if sales_enabled
        else '<span class="hint">Inteligencia de Vendas bloqueada para este cliente no admin.</span>'
    )
    beta_warning = """
    <div class="alert err" style="margin-top:10px">
      <b>Modo online em fase de testes.</b> Os dados ainda podem apresentar divergencias e nao devem ser tratados como 100% confiaveis sem validacao manual.
    </div>
    """
    if offline_only:
        linked_html = '<div class="hint">O modo offline continua disponivel. O modo online exige assinatura ativa.</div>'
        beta_warning = ""
    consolidated_link = (
        '<div style="margin-top:12px"><a class="secondary" href="/online/consolidado">Abrir visão consolidada das contas</a></div>'
        if account_count > 1 else ""
    )
    online_cards = """
      <div class="mode-card">
        <h3>Modo online</h3>
        <p>Quer usar os dados da conta Mercado Livre? Consulte as opcoes de assinatura sem perder seu acesso offline.</p>
        <a class="primary" href="/online">Conhecer modo online</a>
      </div>""" if offline_only else f"""
      <div class="mode-card">
        <h3>Inteligencia de Vendas</h3>
        <p>Abre o modulo de leitura comercial por SKU e MLB usando a mesma conta, o mesmo login e o mesmo vinculo Mercado Livre.</p>
        {sales_card}
      </div>
      <div class="mode-card">
        <h3>Modo online beta</h3>
        <p>Abre o painel online usando a conta Mercado Livre vinculada. Se ainda nao existir vinculo, a ativacao com OAuth comeca automaticamente. Antes de seguir, o sistema exibe um alerta de beta e de possivel divergencia.</p>
        <a class="primary" href="/online">Abrir online beta</a>
        {consolidated_link}
      </div>"""
    body = f"""
    <div class="topbar">
      <div>
        <h1 style="margin:0">Gerador de Dashboard ADS Mercado Livre</h1>
        <small>{_html.escape(version)}</small>
      </div>
      <div style="text-align:right">
        <div style="font-size:13px;color:#475467">Ola, {_html.escape(user_name or 'cliente')}</div>
        <a href="/logout" style="font-size:13px">sair</a>
      </div>
    </div>

    <p>Envie a planilha de vendas do Mercado Livre. O relatorio de publicidade e opcional. O dashboard sera gerado na hora, sem alterar seus arquivos.</p>
    {err_html}
    {linked_html}
    {beta_warning}
    <div class="modebar">
      {online_cards}
      <div class="mode-card">
        <h3>Modo offline</h3>
        <p>Use o XLSX de vendas para analisar produtos, pedidos e Curva ABC. Inclua a publicidade se quiser tambem as metricas de Ads.</p>
        <a class="secondary" href="#offline-form">Usar uploads offline</a>
      </div>
    </div>
    <form method="post" enctype="multipart/form-data" action="/gerar" id="offline-form">
      <label>1. Planilha de vendas do Mercado Livre</label>
      <input type="file" name="sales" accept=".xlsx" required class="upload">
      <div class="hint">Use o arquivo baixado direto do Mercado Livre. Se ele ja tiver abas consolidadas, o app aproveita automaticamente.</div>

      <label>2. Relatorio de publicidade (opcional)</label>
      <input type="file" name="ads" accept=".xlsx" class="upload">
      <div class="hint">Sem este arquivo, as metricas de Ads aparecem como Nao informado. Exemplo: arquivo com aba <b>Relatorio Anuncios patrocinados</b>.</div>

      <button type="submit">Gerar dashboard</button>
    </form>
    <div class="box">
      Cada arquivo pode ter ate 20 MB. Somente vendas: Operacional, Curva ABC e Pedidos. Com publicidade: painel completo de Ads.
    </div>
    """
    return _layout("Painel", body, extra_head)


def render_online_subscription_choice(access_origin: str, checkout_url: str = "", seven_day_trial: bool = False) -> str:
    """Oferta apenas informativa; nunca libera dados online por visitar o checkout."""
    reactivation = access_origin in ("eduzz", "manual_promoted_eduzz")
    verb = "renovar sua assinatura" if reactivation else "assinar"
    explanation = (
        "Sua assinatura Eduzz nao esta ativa. Voce pode continuar usando o modo offline ou renovar sua assinatura."
        if reactivation else
        "O modo offline e gratuito. Para usar dados online, e necessario assinar o programa."
    )
    trial = (
        '<p><b>Oferta verificada:</b> 7 dias de teste gratis para novas assinaturas.</p>'
        if seven_day_trial and not reactivation and checkout_url else ""
    )
    yes = (
        f'<a href="{_html.escape(checkout_url, quote=True)}" rel="noopener noreferrer" '
        f'style="display:inline-block;padding:12px 18px;border-radius:10px;background:#102033;color:#fff;font-weight:800">'
        f'Sim, quero {verb} na Eduzz</a>'
        if checkout_url else
        ('<div class="alert err">A reativacao ainda nao tem uma oferta propria verificada. '
         'O checkout promocional para novas assinaturas nao sera usado para ex-assinantes.</div>'
         if reactivation else
         '<div class="alert err">A oferta online ainda nao tem um checkout verificado. '
         'Por seguranca, nao vamos encaminhar voce para um link de compra incerto.</div>')
    )
    body = f"""
    <h1>Modo online requer assinatura ativa</h1>
    <p>{explanation}</p>
    {trial}
    <p>{'Deseja renovar sua assinatura?' if reactivation else 'Deseja assinar o programa?'}</p>
    <div style="display:flex;gap:12px;flex-wrap:wrap;align-items:center">
      {yes}
      <a href="/" style="display:inline-block;padding:12px 18px;border-radius:10px;border:1px solid #cfd6e4;color:#102033;font-weight:800">Nao, continuar no offline</a>
    </div>
    <p class="hint" style="margin-top:18px">Visitar a pagina da Eduzz nao libera o modo online. O acesso depende da confirmacao da assinatura.</p>
    """
    return _layout("Assinatura do modo online", body)


def render_online_beta_warning(
    linked_client_name: str = "",
    account_count: int = 0,
    slot_limit: int = 1,
    accounts=(),
    selected_account_id=None,
) -> str:
    slot_limit = max(1, int(slot_limit or 1))
    account_count = max(0, int(account_count or 0))
    account_options = []
    for account in accounts or ():
        account_id = int(account["id"])
        label = account["official_store"] or account["nickname"] or account["client_id"]
        selected = account_id == int(selected_account_id or 0)
        account_options.append(f"""
        <label class="account-option">
          <input type="radio" name="account_id" value="{account_id}" {'checked' if selected else ''} required>
          <span>
            <b>{_html.escape(label)}</b>
            <small>{_html.escape(account['client_id'])}</small>
          </span>
        </label>""")
    if account_options:
        account_selection_html = f"""
        <div class="account-title">Selecione a conta que deseja utilizar:</div>
        <div class="account-list">{''.join(account_options)}</div>
        """
    else:
        account_selection_html = (
            f'<div class="alert ok">Conta Mercado Livre vinculada: <b>{_html.escape(linked_client_name)}</b>.</div>'
            if linked_client_name else
            '<div class="hint">Se a conta ainda nao estiver vinculada, ao continuar o fluxo abrira a ativacao automaticamente.</div>'
        )
    if account_options:
        continue_html = f"""
        <form method="post" action="/contas/select">
          <input type="hidden" name="return_to" value="/online?confirmed=1">
          {account_selection_html}
          <div class="account-actions">
            <button type="submit">Continuar mesmo assim</button>
            <a href="/" style="display:inline-block;padding:13px 18px;border-radius:10px;border:1px solid #cfd6e4;color:#102033;font-weight:800;text-decoration:none">Voltar ao painel</a>
          </div>
        </form>
        """
    else:
        continue_html = f"""
        {account_selection_html}
        <div class="account-actions">
          <a href="/online?confirmed=1" style="display:inline-block;padding:13px 18px;border-radius:10px;background:#102033;color:#fff;font-weight:800;text-decoration:none">Continuar mesmo assim</a>
          <a href="/" style="display:inline-block;padding:13px 18px;border-radius:10px;border:1px solid #cfd6e4;color:#102033;font-weight:800;text-decoration:none">Voltar ao painel</a>
        </div>
        """
    extra_head = """
    <style>
      .account-title { margin:16px 0 8px; font-weight:800; }
      .account-list { display:grid; gap:10px; }
      .account-option { display:flex; align-items:center; gap:12px; border:1px solid #d9e1ec; border-radius:10px; padding:12px 14px; cursor:pointer; }
      .account-option:has(input:checked) { border-color:#1e5fbf; background:#eef5ff; }
      .account-option input { width:auto; margin:0; accent-color:#1e5fbf; }
      .account-option span { display:flex; flex-direction:column; gap:3px; }
      .account-option small { color:#667085; }
      .account-actions { display:flex; gap:12px; flex-wrap:wrap; margin-top:18px; }
      .manage-link { display:inline-block; margin-top:16px; font-size:13px; color:#667085; }
    </style>
    """
    body = f"""
    <h1>Modo online beta</h1>
    <p>Voce esta entrando no fluxo online com dados reais.</p>
    <div class="alert err">
      <b>Atencao:</b> este modo esta em fase de testes. Os dados podem apresentar divergencias de conciliacao, variacoes de corte de periodo e leituras ainda nao homologadas.
    </div>
    <div class="alert err">
      Use este modo para validacao assistida. Antes de tomar decisao comercial, confira as informacoes mais sensiveis no Mercado Livre ou no relatorio detalhado offline.
    </div>
    <div class="alert ok"><b>{account_count} de {slot_limit} contas ativas</b></div>
    {continue_html}
    <div>
      <a class="manage-link" href="/contas?return_to=/online">Gerenciar contas vinculadas</a>
    </div>
    """
    return _layout("Modo online beta", body, extra_head)


def render_beta_entry(email: str, linked_client_name: str = "", bridge_ready: bool = False, ml_linked: bool = False) -> str:
    bridge = "Configurada" if bridge_ready else "Pendente: ponte central de identidade/OAuth"
    link = _html.escape(linked_client_name) if linked_client_name else "Nenhuma conta ML vinculada neste usuario"
    body = f"""
    <h1>Ambiente beta privado</h1>
    <p>Usuario autorizado: <b>{_html.escape(email)}</b></p>
    <div class="alert err"><b>Dados reais em avaliacao:</b> este ambiente e separado da producao e pode apresentar divergencias. Nao use o resultado para decisao financeira definitiva.</div>
    <div class="box">
      <p><b>Conta ML local:</b> {_html.escape(link)}</p>
      <p><b>Vinculo local:</b> {"Ativo" if ml_linked else "Nao localizado"}</p>
      <p><b>Ponte compartilhada de identidade/OAuth:</b> {bridge}</p>
      <p><b>Cobranca e webhooks:</b> bloqueados neste beta.</p>
      <p><b>Isolamento:</b> banco, cache, logs e deploy proprios; nenhum cookie, senha ou token e copiado.</p>
    </div>
    <div style="display:flex;gap:12px;flex-wrap:wrap;margin-top:18px">
      <a href="/online" style="display:inline-block;padding:13px 18px;border-radius:10px;background:#102033;color:#fff;font-weight:800;text-decoration:none">Abrir fluxo online beta</a>
      <a href="/" style="display:inline-block;padding:13px 18px;border-radius:10px;border:1px solid #cfd6e4;color:#102033;font-weight:800;text-decoration:none">Voltar ao painel</a>
    </div>
    """
    return _layout("Ambiente beta privado", body)


def render_error_page(message: str, traceback_text: str = "") -> str:
    tb = f'<pre style="white-space:pre-wrap;background:#f5f7fb;border:1px solid #d9e1ec;padding:12px;border-radius:8px;font-size:12px;color:#475467">{_html.escape(traceback_text)}</pre>' if traceback_text else ""
    body = f"""
    <h1>Nao consegui gerar o dashboard</h1>
    <p>Confira a planilha de vendas do Mercado Livre e, se enviado, o relatorio de publicidade.</p>
    <div class="alert err">{_html.escape(message)}</div>
    {tb}
    <p><a href="/">Voltar para o painel</a></p>
    """
    return _layout("Erro", body)


def render_online_cache_pending(message: str, retry_seconds: int = 5) -> str:
    delay_ms = max(1, int(retry_seconds)) * 1000
    body = f"""
    <h1>Preparando o periodo selecionado</h1>
    <p>O dashboard esta coletando os dados desta janela em segundo plano.</p>
    <div class="alert ok">{_html.escape(message)}</div>
    <p>Esta pagina tentara novamente automaticamente.</p>
    <p><a href="javascript:window.location.reload()">Verificar agora</a></p>
    <script>window.setTimeout(function(){{window.location.reload();}}, {delay_ms});</script>
    """
    return _layout("Preparando dashboard", body)


def render_online_cache_blocked(message: str) -> str:
    """Estado fail-closed: não renderiza qualquer dado financeiro parcial."""
    body = f"""
    <h1>Dados financeiros indisponiveis</h1>
    <p>O periodo selecionado nao tem uma comprovacao completa de cobertura. Por seguranca, o dashboard nao exibiu indicadores, tabelas, exportacoes ou recomendacoes financeiras.</p>
    <div class="alert err">{_html.escape(message)}</div>
    <p>Assim que a coleta e a reparacao concluirem, verifique novamente.</p>
    <p><a href="javascript:window.location.reload()">Verificar novamente</a></p>
    """
    return _layout("Integridade de dados", body)


def render_admin_login(error: str = "") -> str:
    err_html = f'<div class="alert err">{_html.escape(error)}</div>' if error else ""
    body = f"""
    <h1>Painel administrativo</h1>
    {err_html}
    <form method="post" action="/admin/login">
      <label>Email</label>
      <input type="email" name="email" required autocomplete="email">
      <label>Senha</label>
      <input type="password" name="password" required autocomplete="current-password">
      <button type="submit">Entrar</button>
    </form>
    """
    return _layout("Admin - Login", body)


def render_admin_users(users, query: str = "", info: str = "", recovery_view: dict | None = None, demo_accounts=(), demo_account_id=None) -> str:
    import time
    info_html = f'<div class="alert ok">{_html.escape(info)}</div>' if info else ""
    recovery_view = recovery_view if isinstance(recovery_view, dict) else {"available": False, "rows": []}
    demo_accounts = list(demo_accounts or [])
    active_demo = next((account for account in demo_accounts if int(account.get("id") or 0) == int(demo_account_id or 0)), None)
    demo_options = "".join(
        f'<option value="{int(account["id"])}">{_html.escape(str(account.get("official_store") or account.get("nickname") or account.get("client_id") or "Conta"))} · {_html.escape(str(account.get("user_email") or ""))}</option>'
        for account in demo_accounts
    )
    demo_html = (
        f'''<div class="alert err" style="margin:18px 0"><b>MODO DEMO ATIVO</b> para a conta selecionada. Nenhum dado persistido foi alterado. <form method="post" action="/admin/demo/deactivate" style="display:inline"><button type="submit" class="danger" style="width:auto;margin:0 0 0 8px">Desativar agora</button></form></div>'''
        if active_demo else
        f'''<div style="border:1px solid #f79009;border-radius:12px;padding:16px;margin:18px 0 22px;background:#fffaeb">
          <div style="font-weight:800;font-size:16px;margin-bottom:6px">Modo Demo / Privacidade</div>
          <div style="font-size:13px;color:#7a2e0e;margin-bottom:14px">Abre o Dash Ads com valores reais e identificadores anonimizados. A seleção é temporária e não grava nem altera dados do cliente.</div>
          <form method="post" action="/admin/demo/activate" style="display:flex;gap:10px;align-items:end;flex-wrap:wrap">
            <label style="margin:0;min-width:320px;flex:1">Conta existente<select name="account_id" required style="width:100%;padding:10px;border:1px solid #cfd6e4;border-radius:8px"><option value="">Selecione uma conta</option>{demo_options}</select></label>
            <button type="submit" style="width:auto;margin:0">Ativar Modo Demo</button>
          </form>
        </div>'''
    ) if demo_options else '<div class="alert err" style="margin:18px 0">Nenhuma conta Mercado Livre ativa está disponível para o Modo Demo.</div>'

    def fmt_ts(ts):
        if not ts:
            return "-"
        try:
            return time.strftime("%d/%m/%Y %H:%M", time.localtime(int(ts)))
        except Exception:
            return "-"

    def fmt_usage_ts(ts):
        return time.strftime("%d/%m/%Y %H:%M UTC", time.gmtime(int(ts))) if ts else "-"

    rows = []
    for u in users:
        status = u["status"] or "pending"
        plan = (u["plan"] or "")[:30]
        has_pwd = "sim" if u["password_hash"] else "nao"
        usage = u.get("usage") or {}
        usage_html = (
            f'<b>Offline:</b> {int(usage.get("offline_30d") or 0)} &nbsp; '
            f'<b>Online:</b> {int(usage.get("online_30d") or 0)}'
            f'<div style="font-size:11px;color:#667085;margin-top:4px">'
            f'Último offline: {fmt_usage_ts(usage.get("last_offline_at"))}<br>'
            f'Último online: {fmt_usage_ts(usage.get("last_online_at"))}</div>'
        )
        origin = u["access_origin"] or "eduzz"
        if origin == "self_service":
            origin_label = '<span class="pill pending">Cadastro proprio</span>'
            origin_note = '<div style="font-size:12px;color:#974b00">Acesso gratuito ao modo offline</div>'
        elif origin == "manual":
            origin_label = '<span class="pill pending">Manual</span>'
            origin_note = '<div style="font-size:12px;color:#974b00">Acesso de teste / cortesia</div>'
        elif origin == "manual_promoted_eduzz":
            origin_label = '<span class="pill active">Manual -> Eduzz</span>'
            origin_note = '<div style="font-size:12px;color:#1b5e20">Teste convertido; controle atual pela Eduzz</div>'
        else:
            origin_label = '<span class="pill active">Eduzz</span>'
            origin_note = '<div style="font-size:12px;color:#667085">Controle atual pela Eduzz</div>'
        beta_enabled = u.get("beta_enabled")
        if beta_enabled is None:
            beta_label = '<span class="pill pending">Beta: regra padrao</span>'
            beta_value = "1"
            beta_button = "Liberar beta"
            beta_class = ""
        elif beta_enabled:
            beta_label = '<span class="pill active">Beta liberado</span>'
            beta_value = "0"
            beta_button = "Bloquear beta"
            beta_class = "danger"
        else:
            beta_label = '<span class="pill suspended">Beta bloqueado</span>'
            beta_value = "1"
            beta_button = "Liberar beta"
            beta_class = ""
        sales_enabled = int(u.get("sales_enabled", 1) or 0) == 1
        if sales_enabled:
            sales_label = '<span class="pill active">Vendas liberada</span>'
            sales_value = "0"
            sales_button = "Bloquear vendas"
            sales_class = "danger"
        else:
            sales_label = '<span class="pill suspended">Vendas bloqueada</span>'
            sales_value = "1"
            sales_button = "Liberar vendas"
            sales_class = ""
        ml_link_html = ""
        ml_account_actions = []
        if u.get("ml_link_label"):
            ml_link_html = (
                f'<div style="font-size:12px;color:#1e3a8a;margin-top:4px">'
                f'Conta ML: <b>{_html.escape(u.get("ml_link_label") or "")}</b>'
                f'</div>'
            )
            if u.get("ml_link_detail"):
                ml_link_html += (
                    f'<div style="font-size:11px;color:#667085">'
                    f'{_html.escape(u.get("ml_link_detail") or "")}'
                    f'</div>'
                )
            ml_link_html += (
                f'<div style="font-size:11px;color:#667085">'
                f'{int(u.get("ml_link_count") or 1)} conta(s) vinculada(s) de '
                f'{int(u.get("ml_slot_limit") or 1)} slot(s) liberado(s)</div>'
            )
            for account in u.get("ml_links") or []:
                account_label = account.get("official_store") or account.get("nickname") or account.get("client_id") or "Conta ML"
                account_detail = account.get("client_id") or ""
                ml_account_actions.append(f'''
                <div style="border:1px solid #d9e1ec;border-radius:8px;padding:6px 8px">
                  <div style="font-size:11px;color:#475467"><b>{_html.escape(str(account_label))}</b>{' · ' + _html.escape(str(account_detail)) if account_detail and account_detail != account_label else ''}</div>
                  <a href="/admin/retention-preview?account_id={int(account['id'])}" style="font-size:11px">Prévia de armazenamento (somente leitura)</a>
                  <form method="post" action="/admin/users/{u['id']}/impersonate">
                    <input type="hidden" name="account_id" value="{int(account['id'])}">
                    <input type="hidden" name="return_to" value="/online?confirmed=1">
                    <button type="submit">Acessar Dash Ads</button>
                  </form>
                  <form method="post" action="/admin/users/{u['id']}/impersonate">
                    <input type="hidden" name="account_id" value="{int(account['id'])}">
                    <input type="hidden" name="return_to" value="/inteligencia-vendas">
                    <button type="submit">Acessar Inteligencia</button>
                  </form>
                </div>''')
            if len(u.get("ml_links") or []) > 1:
                ml_account_actions.insert(0, f'''
                <form method="post" action="/admin/users/{u['id']}/impersonate">
                  <input type="hidden" name="return_to" value="/online/consolidado">
                  <button type="submit">Acessar visão consolidada</button>
                </form>''')
        rows.append(f"""
        <tr>
          <td>{_html.escape(u['email'] or '')}<div style="font-size:12px;color:#667085">{_html.escape(u['name'] or '')}</div>{ml_link_html}</td>
          <td>{origin_label}{origin_note}<div style="margin-top:6px">{beta_label}</div><div style="margin-top:6px">{sales_label}</div></td>
          <td><span class="pill {status}">{status}</span></td>
          <td>{_html.escape(plan)}</td>
          <td>{usage_html}</td>
          <td>{fmt_ts(u['expires_at'])}</td>
          <td>{has_pwd}</td>
          <td>{fmt_ts(u['created_at'])}</td>
          <td class="row-actions">
            <form method="post" action="/admin/users/{u['id']}/reset_password" onsubmit="return confirm('Limpar senha e derrubar sessoes ativas?')">
              <button type="submit">Resetar senha</button>
            </form>
            <form method="post" action="/admin/users/{u['id']}/set_status">
              <input type="hidden" name="status" value="active">
              <button type="submit">Ativar</button>
            </form>
            <form method="post" action="/admin/users/{u['id']}/grant_access" style="display:inline-flex;align-items:center;gap:6px">
              <input type="number" name="days" value="7" min="1" max="365" style="width:76px;padding:6px 8px;border:1px solid #cfd6e4;border-radius:8px">
              <button type="submit">Liberar X dias</button>
            </form>
            <form method="post" action="/admin/users/{u['id']}/set_status">
              <input type="hidden" name="status" value="suspended">
              <button type="submit" class="danger">Suspender</button>
            </form>
            <form method="post" action="/admin/users/{u['id']}/set_beta_access">
              <input type="hidden" name="enabled" value="{beta_value}">
              <button type="submit" class="{beta_class}">{beta_button}</button>
            </form>
            <form method="post" action="/admin/users/{u['id']}/set_sales_access">
              <input type="hidden" name="enabled" value="{sales_value}">
              <button type="submit" class="{sales_class}">{sales_button}</button>
            </form>
            <form method="post" action="/admin/users/{u['id']}/set_ml_slot_limit" style="display:inline-flex;align-items:center;gap:6px">
              <input type="number" name="slot_limit" value="{int(u.get('ml_slot_limit') or 1)}" min="1" max="5" style="width:58px;padding:6px 8px;border:1px solid #cfd6e4;border-radius:8px">
              <button type="submit">Slots ML</button>
            </form>
            {''.join(ml_account_actions)}
          </td>
        </tr>""")

    recovery_rows = []
    for record in recovery_view.get("rows") or []:
        if not isinstance(record, dict):
            continue
        state = "Estagnada" if record.get("stalled") else "Pendente"
        recovery_rows.append(f"""
          <tr>
            <td>{_html.escape(str(record.get('account') or '-'))}<div style="font-size:12px;color:#667085">{_html.escape(str(record.get('user') or '-'))}</div></td>
            <td>{_html.escape(str(record.get('date_from') or '-'))} a {_html.escape(str(record.get('date_to') or '-'))}</td>
            <td><span class="pill {'suspended' if record.get('stalled') else 'pending'}">{state}</span></td>
            <td>{int(record.get('attempts') or 0)}</td>
            <td>{int(record.get('coverage_missing_item_days') or 0)}</td>
            <td>{_html.escape(str(record.get('reason') or '-'))}</td>
            <td>{_html.escape(str(record.get('next_retry_at') or '-'))}</td>
          </tr>""")
    if recovery_view.get("available"):
        recovery_html = f"""
        <div style="border:1px solid #f0c36d;border-radius:12px;padding:16px;margin:18px 0 22px;background:#fffaf0">
          <div style="display:flex;justify-content:space-between;gap:12px;align-items:baseline;flex-wrap:wrap">
            <div style="font-weight:800;font-size:16px">Recuperacao de integridade por conta</div>
            <div style="font-size:12px;color:#667085">Somente leitura: nao inicia coleta e nao exibe valores financeiros.</div>
          </div>
          <div style="font-size:13px;color:#667085;margin:8px 0">{int(recovery_view.get('artifact_pending') or 0)} recorte(s) aguardando certificacao, {int(recovery_view.get('source_pending') or 0)} outra(s) pendencia(s), {int(recovery_view.get('stalled') or 0)} estagnada(s).</div>
          <details>
            <summary style="cursor:pointer;font-size:13px;color:#344054">Ver detalhes de {len(recovery_rows)} janela(s) e ultima medicao registrada</summary>
            <div style="font-size:12px;color:#667085;margin:8px 0">Ultima medicao registrada nas tentativas: {int(recovery_view.get('coverage_missing_item_days') or 0)} dias-item; nao representa cobertura atual comprovada.</div>
            <div style="max-height:320px;overflow:auto"><table style="min-width:940px;margin:0">
            <thead><tr><th>Conta / cliente</th><th>Janela</th><th>Estado</th><th>Tentativas</th><th>Ultima medicao de lacuna</th><th>Motivo seguro</th><th>Proxima tentativa</th></tr></thead>
            <tbody>{''.join(recovery_rows) if recovery_rows else '<tr><td colspan="7" style="text-align:center;color:#1b5e20;padding:18px">Nenhuma janela pendente registrada.</td></tr>'}</tbody>
            </table></div>
          </details>
        </div>"""
    else:
        recovery_html = f"""
        <div class="alert pending" style="margin:18px 0">{_html.escape(str(recovery_view.get('message') or 'Diagnostico de recuperacao indisponivel no agente.'))} Nenhuma acao de coleta foi iniciada.</div>"""

    extra_css = "main { max-width: 1100px; }"
    body = f"""
    <div style="display:flex;justify-content:space-between;align-items:center">
      <h1 style="margin:0">Clientes</h1>
      <div><a href="/admin/logout">sair</a></div>
    </div>
    {info_html}
    {demo_html}
    {recovery_html}
    <form method="get" action="/admin" style="margin:18px 0">
      <input type="text" name="q" value="{_html.escape(query)}" placeholder="Buscar por email ou nome">
      <button type="submit" style="width:auto;display:inline-block;margin-left:8px">Buscar</button>
    </form>
    <form method="post" action="/admin/beta-sync-all" style="margin:0 0 18px" onsubmit="return confirm('Sincronizar agora os usuarios com regra beta explicita e suas contas Mercado Livre?')">
      <button type="submit" style="width:auto">Sincronizar usuarios e contas com o beta</button>
    </form>
    <div style="border:1px solid #d9e1ec;border-radius:12px;padding:16px;margin:18px 0 22px;background:#f8fafc">
      <div style="font-weight:800;font-size:16px;margin-bottom:6px">Liberar acesso manual</div>
      <div style="font-size:13px;color:#667085;margin-bottom:14px">
        Ideal para teste, cortesia ou liberar um cliente por um periodo especifico sem depender da Eduzz.
      </div>
      <form method="post" action="/admin/users/manual_access" style="display:grid;grid-template-columns:2fr 1.5fr 1fr 1fr auto;gap:10px;align-items:end">
        <div>
          <label style="margin:0 0 6px">Email</label>
          <input type="email" name="email" required placeholder="cliente@email.com">
        </div>
        <div>
          <label style="margin:0 0 6px">Nome</label>
          <input type="text" name="name" placeholder="Nome do cliente">
        </div>
        <div>
          <label style="margin:0 0 6px">Plano</label>
          <input type="text" name="plan" value="cortesia" placeholder="cortesia">
        </div>
        <div>
          <label style="margin:0 0 6px">Dias</label>
          <input type="number" name="days" value="7" min="1" max="365">
        </div>
        <div>
          <button type="submit" style="margin-top:0;width:auto;white-space:nowrap">Criar / liberar</button>
        </div>
      </form>
    </div>
    <div style="border:1px solid #d9e1ec;border-radius:12px;padding:16px;margin:18px 0 22px;background:#f8fafc">
      <div style="font-weight:800;font-size:16px;margin-bottom:6px">Vincular conta ML manualmente</div>
      <div style="font-size:13px;color:#667085;margin-bottom:14px">
        Use este bloco quando o OAuth estiver indisponivel ou quando voce precisar atrelar uma conta ML ja conhecida a um usuario especifico.
      </div>
      <form method="post" action="/admin/users/bind_ml_link" style="display:grid;grid-template-columns:1.5fr 1fr 1fr 1fr;gap:10px;align-items:end">
        <div>
          <label style="margin:0 0 6px">Email do usuario</label>
          <input type="email" name="email" required placeholder="cliente@email.com">
        </div>
        <div>
          <label style="margin:0 0 6px">Client ID</label>
          <input type="text" name="client_id" required placeholder="conta-ativa">
        </div>
        <div>
          <label style="margin:0 0 6px">ML user ID</label>
          <input type="text" name="ml_user_id" placeholder="14252670">
        </div>
        <div>
          <label style="margin:0 0 6px">Advertiser ID</label>
          <input type="text" name="advertiser_id" placeholder="164424">
        </div>
        <div>
          <label style="margin:0 0 6px">Nickname</label>
          <input type="text" name="nickname" placeholder="LONAS_ONLINE">
        </div>
        <div>
          <label style="margin:0 0 6px">Loja oficial</label>
          <input type="text" name="official_store" placeholder="Lonas Online">
        </div>
        <div>
          <label style="margin:0 0 6px">Seller ID</label>
          <input type="text" name="seller_id" placeholder="opcional">
        </div>
        <div>
          <label style="margin:0 0 6px">Site ID</label>
          <input type="text" name="site_id" value="MLB" placeholder="MLB">
        </div>
        <div>
          <label style="margin:0 0 6px">Slot (1 a 5)</label>
          <input type="number" name="slot_number" value="1" min="1" max="5">
        </div>
        <div style="grid-column:1 / -1">
          <button type="submit" style="margin-top:0;width:auto;white-space:nowrap">Vincular conta ML</button>
        </div>
      </form>
    </div>
    <table>
      <thead>
        <tr><th>Email/Nome</th><th>Origem</th><th>Status</th><th>Plano</th><th>Uso (30 dias UTC)</th><th>Expira em</th><th>Senha?</th><th>Criado</th><th>Acoes</th></tr>
      </thead>
      <tbody>
        {''.join(rows) if rows else '<tr><td colspan="9" style="text-align:center;color:#667085;padding:24px">Nenhum cliente encontrado.</td></tr>'}
      </tbody>
    </table>
    """
    return _layout("Admin - Clientes", body, f"<style>{extra_css}</style>")
