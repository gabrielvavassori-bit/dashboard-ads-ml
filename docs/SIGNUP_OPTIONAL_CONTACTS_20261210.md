# Cadastro gratuito: contatos opcionais — 10/12/2026

## Causa comprovada

Base tradicional c349b112. CNPJ vazio ja era aceito pelo HTTP e nao tinha required no HTML. Telefone +55 era reduzido a 12/13 digitos e rejeitado pelo limite nacional10/11; mensagem conjunta confundia telefone com CNPJ. Testes novos reproduziram3 errosHTTP e5falhas antes da correcao. Nao ha prova do valor efetivamente preenchido pelo cliente; nao afirmar que CNPJ vazio causou o caso real.

## Correcao e invariante REGRESSION-090

Ambos opcionais. Normalizacao de +55,0055 e prefixo55 somente com comprimento internacional; preservar DDD55 nacional. Sem truncar excesso/numero estrangeiro para inventar telefone valido. Mascara progressiva DDD+fixo/celular, teclado numerico, ajuda acessivel e erros separados. CNPJ alfanumerico mantido, sem nova identificacao CPF/CNPJ, sem mudar vinculo Eduzz por email ou assinatura. Dados invalidos nao enviam email; cadastro continua dependente de comprovacao por link.

## Provas

-3 testes HTTP direcionados passaram (incluem6casos opcionais/internacionais,4invalidos e ativacao somente por email).
-3 testes HTML/JavaScript real em Node passaram: campo opcional, colagem, digitacao, exclusao, estrangeiro e excesso.
-Browser local CUA: +55 aceito, CNPJ vazio valido e required=false; DDD55 preservado no screenshot. Nenhum POST ou email real nesse teste visual.
-Suite completa:465 testes em137.001s OK. Guard por app.py/templates.py/self_signup com --run exit0. Catalogo central:2 testes OK. CI/deploy/producao ainda pendentes.

Sem alteracao de SQL, conta de cliente, preco, assinatura, credencial ou chamada Mercado Livre. Rollback somente de codigo para c349b112. Publicacao tradicional separada do agente; nao disparar outro deploy dele nem repetir backups. Respeitar janela autorizada sem interromper SERP/coleta ativa.

Orientacao de formato/ajuda segue [W3C WAI](https://www.w3.org/WAI/tutorials/forms/instructions/); isto nao e pesquisa de popularidade de formatos.
