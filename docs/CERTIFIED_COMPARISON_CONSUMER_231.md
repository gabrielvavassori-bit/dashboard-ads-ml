# #231 — consulta de prontidão, primeira fatia do consumidor

Base fixa `099acd2` de origin/main. O produtor está em agente-ml PR236; esta fatia **não** conclui a tela ou a continuidade diária.

GET `/online/comparison-readiness?period=7d|15d|30d` exige sessão e direito de acesso online existentes. A conta vem exclusivamente do vínculo selecionado na sessão; aliases de cliente, datas customizadas e parâmetros duplicados são recusados. O bridge usa a autenticação central existente para um GET de metadados do agente. Não inicia coleta nem grava dados.

A resposta limpa distingue solicitado/servido, duração, adjacência, datas ISO canônicas, geração e publication_id. Rejeita conta diferente, futuro, flags de prontidão incompatíveis e declaração de valores financeiros incluídos. A resposta privada válida tem `Cache-Control: no-store` e `Vary: Cookie`.

TDD HTTP real com upstream loopback/SQLite temporário/relógio fixo: inicialmente404; após a rota,200 com dupla preservada. A asserção no-store falhou antes do ajuste e passou depois. Repetição atual:1 teste OK em1.302s. Não houve rede externa, ML, e-mail ou dados reais. O teste está ligado a REGRESSION-104 no manifesto e ao CI existente; é só proteção inicial de metadados, não validação da invariante conjunta.

Pendentes: renderizar a dupla selada com os valores e séries da mesma publicação, vincular consultas por anúncio à geração, polling/avanço automático da tela, corte comum do consolidado, preservar proveniência independente de devoluções/visitas, testes completos das variantes de erro, revisão desta fatia, deploy e prova de runtime. A consulta ainda não é chamada pela página. Não marcar classe E ou encerrar #231.

Revisão inicial `ee20e76`: Standards sem violação; Spec encontrou duas respostas inválidas não rejeitadas corretamente (estado ready sem dupla e state como lista/objeto). O teste HTTP ampliado reproduziu os três casos RED; validação de tipos e flags antes do retorno antecipado produziu GREEN em1.336s. Suíte completa anterior a esse delta:423 testes OK em90.023s. Guard amplo anterior ao delta em conferência; revisão/repetição final pendentes. Nada publicado.
