# Auditoria técnica do NEXUS

Data da análise: 2026-12-04  
Escopo da revisão inicial: repositório de aplicação, testes, migrations, CI e documentação. Na auditoria inicial, nenhum arquivo de código foi alterado. Os comentários sobre algoritmos explicam o motivo e o limite observado de cada abordagem.

**Atualização posterior:** NX-001, NX-004 e NX-005 foram implementados. Após NX-004, a suíte completa passou (122 testes) com fixture PostgreSQL isolado, e `alembic check` não detectou operações pendentes. A checagem de markup e os 3 testes do rate limiter passaram. A conexão PostgreSQL funciona fora do sandbox; dentro dele, o socket local é bloqueado.

## 1. Resumo executivo

O projeto tem uma separação reconhecível entre cliente PNCP, parser, serviço, repository, API e frontend. Os mecanismos centrais declarados estão presentes: chave única `numeroControlePNCP`, UPSERT PostgreSQL, hash SHA-256 do payload canonicalizado, checkpoint confirmado na mesma transação dos registros, advisory lock de sessão e retry com backoff/`Retry-After`. O lock é liberado em `finally`; se o unlock falha, a conexão é invalidada antes de voltar ao pool.

Não confirmei injeção SQL, XSS por `innerHTML`, exposição direta de mensagens operacionais pela API, segredo versionado, divergência entre models e migration inicial, nem uma falha no cálculo do hash. A API valida UF, limites e tamanho do termo; a construção dos filtros usa SQLAlchemy com parâmetros e escaping.

Os riscos técnicos mais relevantes encontrados são:

1. **NX-002 — limitação de origem:** checkpoint por página não é snapshot. Mudanças no conjunto PNCP entre tentativas podem deslocar offsets; o endpoint consultado não documenta cursor/snapshot.
2. **NX-003 — risco futuro de escala:** faltam índices para UF, prazo e busca textual, mas no banco medido (2.619 linhas) as consultas ficaram abaixo de 11 ms; não há justificativa atual para criar índices.
3. **NX-001, NX-004 e NX-005 resolvidos:** quarentena de registros, favicon como elemento `<link>` e testes do rate limiter.
4. As primeiras verificações dentro do sandbox não conseguiam abrir o socket local; fora dele, a suíte e `alembic check` passaram.

Severidades representam risco técnico no escopo atual; não implicam exploração ou impacto já observado em produção. Autenticação/autorização e gestão de atas são pendências de produto já reconhecidas, não bugs desta auditoria.

## 2. Achados por severidade

| ID | Severidade | Categoria | Arquivo:linha | Descrição | Impacto | Como corrigir |
|---|---|---|---|---|---|---|
| NX-001 | Alta | Ingestão / qualidade de dados | `app/pncp/client.py:290-325`; `app/services/licitacao_service.py:57-88`; `app/repositories/licitacao_repository.py:295-380` | **Resolvido:** a ingestão aceita registros válidos da página e audita registros rejeitados com o checkpoint. | O registro inválido deixa de bloquear páginas posteriores. O checkpoint e os avisos são confirmados atomicamente. | Implementado com amostras limitadas, sanitizadas e expostas pela API/UI; suíte completa e teste PostgreSQL passaram. |
| NX-002 | Média | Ingestão / consistência de paginação | `app/services/licitacao_service.py:30-34,56-62`; `app/pncp/client.py:201-215,287-292`; `README.md:241-262` | O checkpoint guarda a página. Se o conjunto mudar entre tentativas, um offset pode passar a apontar para registros diferentes. O [manual do PNCP](https://www.gov.br/pncp/pt-br/pncp/manuais/ManualPNCPAPIConsultasVerso1.0.pdf/%40%40download/file#page=25) descreve paginação numerada; não foi identificado cursor/snapshot para esse endpoint. | Pode haver registros omitidos ou repetidos quando a fonte muda durante a coleta. UPSERT evita duplicidade no banco, mas não garante completude. | Não reiniciar toda a UF indiscriminadamente: o prazo total da consulta é limitado e o PNCP pode responder lentamente. Reavaliar se a fonte oferecer cursor/snapshot; até lá, manter a limitação explícita e planejar reconciliação periódica adequada à janela de dados. |
| NX-003 | Baixa | Banco / desempenho em escala | `app/database/models.py:20-51`; `app/repositories/licitacao_repository.py:489-520` | Não há índices secundários para UF, prazo ou descrição; a busca usa `ILIKE` com curinga. `EXPLAIN ANALYZE` no banco atual (2.619 linhas) mostrou varreduras sequenciais, mas execução abaixo de 11 ms. | Sem impacto de desempenho relevante no volume observado. O custo pode crescer com o volume da tabela. | Não adicionar índices sem evidência de latência no volume atual. Medir novamente com crescimento e criar migration para os índices que o plano e o workload justificarem. |
| NX-004 | Baixa | Frontend / HTML | `frontend/index.html:11`; `tests/test_frontend_markup.py` | **Resolvido:** a declaração de favicon de 32 px agora é um elemento `<link>` válido. | O navegador reconhece o favicon declarado e não renderiza o fragmento como texto. | Implementado e coberto por parser HTML da biblioteca padrão; 1 teste focado passou. |
| NX-005 | Média | Testes / segurança | `tests/test_rate_limit.py`; `app/core/rate_limit.py:63-106` | **Resolvido:** testes ASGI cobrem token bucket, resposta `429`, cabeçalhos, escopo `/api/` e a cadeia de proxies confiáveis. | Regressões nos controles exercitados agora falham no teste dedicado. | Implementado; 3 testes focados passaram. |

## 3. Detalhamento dos achados Críticos e Altos

Não foram confirmados achados Críticos. NX-001 foi o achado Alto da auditoria inicial e está resolvido, com cobertura de serviço e PostgreSQL. Não há outros achados Altos ou Críticos.

### NX-001 — registro inválido bloqueia a página de coleta

Trecho que causava o problema na revisão inicial, em `app/pncp/client.py:290-325`:

```python
for indice, licitacao in enumerate(licitacoes_pagina, start=1):
    try:
        if incluir_payload:
            pagina_normalizada.append(registro_para_persistencia(licitacao))
        else:
            pagina_normalizada.append(normalizar_licitacao(licitacao))
    except RegistroPNCPInvalidoError as erro:
        falha = requests.exceptions.RequestException(...)
        raise falha from erro
```

Na revisão inicial, a lista inteira era normalizada antes de chamar `ao_processar_pagina`, descartando a página inteira ao encontrar um inválido. A implementação atual só aplica quarentena quando há `incluir_payload`, callback de persistência e callback de auditoria; o uso comum do cliente continua falhando explicitamente diante de dados inválidos. O serviço acumula as rejeições da página e passa essas informações ao repository, que confirma registros válidos, resumo e checkpoint na mesma transação (`app/services/licitacao_service.py:57-88`; `app/repositories/licitacao_repository.py:324-380`).

Na revisão inicial, o registro inválido voltava a ser lido quando a execução retomava `paginas_consultadas + 1`. A resolução grava somente página, posição e motivo de validação limitado; o payload original não é copiado para o resumo. O total é exato, enquanto as amostras são limitadas a 50 para conter o tamanho do JSONB (`app/repositories/licitacao_repository.py:295-321`).

Validação posterior: suíte completa (118 testes) aprovada fora do sandbox; o teste de integração PostgreSQL de checkpoint/quarentena passou usando schema aleatório isolado. `alembic check` no banco configurado também concluiu sem operações pendentes.

## 4. Resultado dos comandos executados

Comandos foram executados no ambiente `.venv` disponível no workspace, em 2026-12-04.

| Comando | Resultado |
|---|---|
| `./.venv/bin/python -m pytest -q` | Não concluiu dentro de aproximadamente 60 segundos e foi interrompido manualmente (exit 130), sem produzir resumo. Portanto, nenhum resultado global de testes pode ser declarado. |
| `./.venv/bin/python -m pytest -q --ignore=tests/test_persistence_postgresql.py` | Também permaneceu sem saída por aproximadamente 60 segundos e foi interrompido (exit 130). |
| `./.venv/bin/python -m pytest -q tests/test_api_route.py` | Permaneceu sem saída por 30 segundos e foi interrompido (exit 130). Falha/causa não determinada. |
| Suíte completa fora do sandbox (`pytest.main(["-q"])`, `NEXUS_TEST_DATABASE_URL` apontada ao banco local) | Passou: 118 testes. O fixture criou e removeu schemas aleatórios isolados. |
| Suíte completa após NX-005, fora do sandbox, com o mesmo fixture isolado | Passou: 121 testes. |
| Suíte completa após NX-004, fora do sandbox, com o mesmo fixture isolado | Passou: 122 testes. |
| `pytest -q tests/test_frontend_markup.py` | Passou: 1 teste. |
| `pytest -q tests/test_rate_limit.py` | Passou: 3 testes focados. |
| `pytest -q tests/test_persistence_postgresql.py::test_checkpoint_persiste_validos_e_rejeicoes_na_mesma_transacao` fora do sandbox | Passou: 1 teste. |
| `./.venv/bin/python -m pip check` | Passou: `No broken requirements found.` |
| `./.venv/bin/python -m pip_audit` | Não executado: módulo `pip_audit` não está instalado (`No module named pip_audit`). |
| `./.venv/bin/ruff check .` | Não executado: `ruff` não está instalado no `.venv`. |
| `./.venv/bin/flake8 .` | Não executado: `flake8` não está instalado no `.venv`. |
| `./.venv/bin/mypy app` | Não executado: `mypy` não está instalado no `.venv`; também não há configuração de mypy/ruff/flake8 identificada nos arquivos do repositório. |
| `./.venv/bin/python -m alembic check` | Não concluiu: conexão PostgreSQL falhou com `psycopg2.OperationalError`. Sem banco não foi possível comparar schema vivo, models e migrations. |
| `./.venv/bin/python -m alembic check` fora do sandbox | Passou: `No new upgrade operations detected.` |
| `node --check frontend/app.js && node --check frontend/api.js && node --check frontend/prazo.js && node --check frontend/theme.js` | Passou (exit 0). O CI usa `--input-type=module` para os módulos ES; o comando acima também verificou a sintaxe dos quatro arquivos no Node local. |
| `git ls-files .env .env.example` | Apenas `.env.example` está versionado; `.env` está ignorado pelo Git. O conteúdo de `.env` não foi lido. |
| `EXPLAIN (ANALYZE, BUFFERS)` nas consultas de UF/prazo, ordenação e ILIKE | Banco consultado: 2.619 linhas; scans sequenciais. Tempo observado: 1,2–1,8 ms para filtros/ordenação e 10,9 ms para `ILIKE '%material%'`, sem resultados vigentes para esses filtros. |
| Consulta única ao PNCP com `tamanhoPagina=500`, timeout de 15s | Inconclusiva: terminou em `ReadTimeout`. Não prova rejeição do parâmetro nem sucesso; por isso não foi alterado o tamanho de página. |

O workflow `.github/workflows/tests.yml:1-72` executa Python 3.10 e 3.14 com PostgreSQL 16, instala `requirements-test.txt`, roda `pip check`, auditoria com `pip-audit`, Pytest e checagem de sintaxe JS. Não há etapa de lint, type check ou `alembic check` independente; os testes PostgreSQL chamam `command.check` dentro de cada fixture (`tests/test_persistence_postgresql.py:17-46`). O ambiente local não permitiu confirmar execução bem-sucedida do workflow.

As dependências listadas nos dois requirements estão fixadas por versão e `pip check` não apontou conflito. A auditoria de vulnerabilidades não foi possível localmente, então não declaro as dependências livres de vulnerabilidades.

## 5. Revisão técnica por área

### Estrutura, dependências e configuração

- Entry points encontrados: `app/main.py` (FastAPI) e `app/cli.py` (CLI). Camadas: `app/pncp`, `app/services`, `app/repositories`, `app/database`, `app/core`; migrations em `alembic/`; interface em `frontend/`; testes em `tests/`.
- `requirements.txt` e `requirements-test.txt` foram lidos. Não há `pyproject.toml`, `setup.cfg`, `tox.ini`, `mypy.ini` nem configuração de Ruff/Flake8 observada no inventário.
- `DATABASE_URL`/`POSTGRES_URL` vêm do ambiente ou `.env` via `python-dotenv` (`app/core/config.py:3-24`). `.env` não está versionado. Nenhuma credencial hardcoded foi confirmada nos arquivos analisados.
- Nenhum módulo de código-fonte foi excluído da leitura. Foram analisados todos os módulos Python, JS, HTML, CSS, migration, workflow, testes, requirements e README. Os arquivos binários de imagens/fontes/ícones não foram inspecionados visualmente ou por metadados; não foram identificados como lógica executável.

### Cliente PNCP e ingestão

- Timeout por requisição é limitado a 30 segundos e reduzido ao prazo restante; tentativas são limitadas a cinco, com backoff exponencial, status transitórios definidos e suporte a `Retry-After` em segundos/data HTTP (`app/pncp/client.py:17-24,60-97,101-175`). O prazo total é 300 segundos por consulta e cada loop verifica esse prazo (`app/pncp/client.py:51-68,179-215`). Não encontrei loop sem limite de tempo/páginas.
- O cliente rejeita `totalPaginas` inválido e acima do limite de 110 páginas (160 para SP), e encerra quando a página atual alcança o total (`app/pncp/client.py:222-246,287-292`). O limite é de páginas, não de quantidade real de registros por página recebida; não há validação de `len(data)` contra um tamanho de página conhecido.
- O checkpoint e o UPSERT estão na mesma sessão/transação (`app/repositories/licitacao_repository.py:273-306`). A atomicidade foi confirmada por leitura; integração real não pôde ser exercitada por indisponibilidade do banco local.
- O advisory lock é de sessão e tem chave global fixa. Seu escopo limita uma coleta concorrente no banco; `finally` tenta liberar e invalida a conexão quando o unlock falha (`app/repositories/licitacao_repository.py:22-54`). Não confirmei deadlock ou lock vazado no fluxo normal.
- O reuso recente filtra parâmetros idênticos e somente execuções `concluida`, exigindo conclusão dentro da janela (`app/repositories/licitacao_repository.py:115-151`; TTL padrão 900s em `app/core/config.py:27-39`). Não encontrei reuso de execução parcial como completa.
- A coleta nacional é sequencial, captura falha por UF e continua para a próxima, com espera de cinco segundos (`app/services/coleta_nacional_service.py:16-58`). Seu resultado agregado é da execução atual; a validação operacional nacional segue pendente no README.
- Limitação confirmada em NX-002: checkpoint por número de página não é snapshot imutável do PNCP. O README reconhece que a paginação pode mudar (`README.md:256-262,728-731`).

### Parser, dados e hash

- O parser valida objetos, campos obrigatórios, textos opcionais, UF, inteiros, decimais finitos e datas ISO (`app/pncp/parser.py:10-134`). Campos numéricos opcionais com tipo inesperado geram erro; registro inválido não é descartado silenciosamente, mas causa o bloqueio descrito em NX-001.
- Data sem fuso é interpretada como `America/Sao_Paulo`; data com offset conserva o fuso (`app/pncp/parser.py:122-134`). Datas malformadas são rejeitadas. A precisão e semântica dos campos da fonte PNCP não foram validadas contra amostras vivas da API durante esta auditoria.
- O SHA-256 cobre o payload JSON completo, serializado com chaves ordenadas, sem espaços irrelevantes e UTF-8 (`app/repositories/licitacao_repository.py:176-183`). A atualização do snapshot é condicionada a hash diferente (`app/repositories/licitacao_repository.py:225-235`). Essa canonicalização evita tratar apenas a ordem de chaves como alteração; alterações reais de valores/campos mudam o hash. Não confirmei falso “sem mudança” no algoritmo lido.
- Os dados estruturados normalizados são atualizados em todo UPSERT; o hash condiciona somente a escrita do snapshot (`app/repositories/licitacao_repository.py:185-213,225-235`).

### Banco e migrations

- A unicidade de `numero_controle_pncp` está no model e na migration inicial. O conflito do UPSERT usa essa chave (`app/database/models.py:20-22`; `alembic/versions/0001_initial_persistence.py`, tabela `licitacoes`; `app/repositories/licitacao_repository.py:197-213`).
- Models e migration inicial aparentam corresponder nos campos, tipos, chaves e constraints lidos. O `alembic check` executado fora do sandbox no banco local concluiu sem operações pendentes.
- Filtros reais: data de encerramento, UF opcional, prazo máximo e texto com `icontains`; ordenação por prazo e número; paginação `OFFSET/LIMIT` (`app/repositories/licitacao_repository.py:366-398`). A ausência de índices é NX-003. A query não usa SQL montado por concatenação; `icontains(..., autoescape=True)` trata curingas de busca (`app/repositories/licitacao_repository.py:382-386`).
- Existem constraints de status e contagens não negativas em `SyncExecucao` (`app/database/models.py:57-62` e migration). Não observei constraint para UF válida, sinal/precisão do valor estimado ou coerência temporal; não classifico isso como bug confirmado porque os dados são validados parcialmente no parser e as regras de domínio não foram especificadas.

### API e segurança

- `/api/licitacoes` valida página, tamanho, prazo e tamanho do termo com `Query`, normaliza UF/termo e valida UF contra a lista oficial (`app/main.py:45-60`). SQL injection não foi identificada: filtros são expressões SQLAlchemy parametrizadas (`app/repositories/licitacao_repository.py:372-398`).
- Erros de consulta retornam mensagem genérica e registram apenas o tipo da exceção (`app/main.py:77-84`). Não encontrei exposição da mensagem/DSN nessa rota.
- CSP, `nosniff`, frame denial, referrer policy e permissions policy são aplicados (`app/main.py:16-42`). Rate limit está registrado como middleware e restringido ao caminho `/api/` (`app/main.py:13-14`; `app/core/rate_limit.py:63-106`); portanto está aplicado à rota atual. O estado é local ao processo e essa limitação está documentada (`app/core/rate_limit.py:1`; `README.md:420-434`).
- `NEXUS_TRUSTED_PROXY_CIDRS` é uma lista explícita de redes confiáveis; o cabeçalho XFF só é considerado quando o peer está numa dessas redes (`app/core/rate_limit.py:11-16,39-61`). Os testes NX-005 cobrem essa confiança e o peer direto.
- O middleware de rate limit agora tem cobertura dedicada em `tests/test_rate_limit.py`, incluindo peers diretos, proxy confiável, limite estourado e rota fora de `/api/` (NX-005 resolvido).
- Não encontrei `innerHTML`, `document.write` ou `eval` no frontend. A função `h()` cria elementos e acrescenta textos como nós (`frontend/app.js:8`); conteúdo retornado pela API não é interpretado como HTML. Links externos são limitados a `http(s)` e abertos com `noopener noreferrer` (`frontend/api.js:8,25`; `frontend/app.js:34`).
- A busca aborta requisição anterior e aplica timeout de 15s (`frontend/app.js:14-21`; `frontend/api.js:28-63`). Erros HTTP, formato, timeout e rede são convertidos em mensagens genéricas.
- Autenticação e autorização não estão implementadas, conforme pendência documentada (`README.md:724-737`); registrar como requisito futuro para contexto multiusuário, não como bug atual.

### Testes, CI e qualidade

- Testes existentes cobrem parser/validação, paginação, retry, CLI, API, rate limiter e persistência PostgreSQL. Não há teste de concorrência real do advisory lock. A suíte completa passou (118 testes) fora do sandbox; o teste PostgreSQL de NX-001 passou no schema isolado.
- A suíte sem acesso de rede ao sandbox ficou sem saída; fora dele os testes terminaram normalmente. Isso indica que a execução anterior estava limitada pelo sandbox, não que a suíte em si tenha falhado.
- CI inclui PostgreSQL 16 e matriz Python 3.10/3.14, `pip check`, pip-audit, Pytest e sintaxe JS (`.github/workflows/tests.yml`). Não inclui lint, mypy ou verificação Alembic isolada.
- Não encontrei funções ou classes de implementação duplicadas que justifiquem um achado. `app/core/logger.py` existe, mas a API usa `logging` diretamente e não observei uso do módulo no inventário de imports; é um indício de código morto de baixa prioridade, não incluído como defeito funcional.

## 6. Limitações da auditoria

- O PostgreSQL local e o schema implantado foram acessíveis fora do sandbox. A verificação Alembic passou; EXPLAIN foi medido no volume atualmente disponível, sem representar carga de produção futura.
- `pip-audit`, Ruff, Flake8 e mypy não estavam instalados. A auditoria de vulnerabilidades das versões fixadas está pendente.
- Uma chamada ao PNCP com `tamanhoPagina=500` excedeu o timeout de 15 segundos; a aceitação do parâmetro e o formato ao vivo permanecem não verificados nesta execução.
- Não foram executados testes de carga, fuzzing de JSON, análise de acessibilidade ou análise visual de assets binários.
- Páginas do PNCP podem mudar entre execuções; a extensão prática das lacunas depende da estabilidade e semântica da paginação externa.

## 7. Plano de correção priorizado

1. **NX-001 resolvido (PR #23):** quarentena sanitizada e checkpoint atômico, cobertos por testes PostgreSQL.
2. **NX-002 em aberto por limitação da fonte:** manter a limitação documentada; reavaliar se PNCP fornecer cursor/snapshot ou estratégia de reconciliação que caiba no prazo operacional.
3. **NX-003 sem correção agora:** reavaliar índices quando volume e latência crescerem; os planos medidos no banco atual não justificam migration.
4. **NX-005 resolvido (PR #24):** testes ASGI do rate limiter adicionados.
5. **NX-004 resolvido:** favicon corrigido e markup coberto por teste.
6. **Qualidade operacional:** manter o teste completo e o `alembic check` na CI; executar `pip-audit` quando a ferramenta estiver disponível e adicionar logs estruturados para coleta.

