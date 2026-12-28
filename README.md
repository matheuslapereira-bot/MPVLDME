# Monitor de passagens aéreas · Lua de mel 2027

Monitora a cada 12 horas os preços da viagem **Belo Horizonte (CNF) → Amsterdam (AMS) em 08/08/2027** e
**Roma (FCO/CIA) → Belo Horizonte (CNF) em 27/08/2027**, para 2 adultos, guarda o histórico, analisa
tendências e envia alertas no Telegram (e, se quiser, por e-mail) quando aparece uma oportunidade.

Tudo roda no GitHub, sem servidor próprio e sem depender do seu computador ou navegador:

| Peça | Onde roda | Custo |
|---|---|---|
| Agendador (a cada 12 h) | GitHub Actions (`.github/workflows/monitor.yml`) | grátis |
| Backend de coleta e análise | Python (`monitor/`) dentro do Actions | grátis |
| Banco de dados | SQLite (`data/monitor.db`), versionado no próprio repositório | grátis |
| Painel web | GitHub Pages (`web/` + `data.json` gerado a cada execução) | grátis (repositório público, ou privado com GitHub Pro) |
| Alertas | Telegram Bot API, e-mail SMTP e aba "Alertas" do painel | grátis |
| Preços | SerpApi → Google Flights | grátis até 250 buscas/mês; US$ 25/mês para 1.000 |

## 1. Planejamento técnico (fontes de dados e limitações)

| Fonte pedida | Situação | Como o app trata |
|---|---|---|
| **Google Flights** | Sem API oficial. A SerpApi oferece acesso autorizado e pago aos resultados. | **Fonte principal.** Busca multidestinos, as opções de volta e o preço final no vendedor (tarifa, mala, restrições). |
| **Skyscanner** | API só para parceiros comerciais aprovados. | Não usada. Não há acesso autorizado para pessoa física. |
| **Kayak** | API só para parceiros. Raspar o site viola os termos de uso. | Não usada. |
| **TAP e sites das companhias** | Sem API pública de preços. Raspar viola os termos de uso. | O Google Flights já inclui TAP, KLM, Air France, SWISS, LATAM etc. Quando a SerpApi consulta as opções de compra, o preço é **confirmado no vendedor** (geralmente a própria companhia). Cada alerta traz o link. |
| **Duffel** (opcional) | API de venda direta das companhias. A busca é gratuita, mas exige conta *live* aprovada. | Integrada. Basta criar o secret `DUFFEL_TOKEN`. Tokens de teste são recusados para não gravar voos fictícios. |
| Amadeus Self-Service | Desativada em 2026. | Não usada. |

**Como a coleta funciona (por execução):**

1. Busca multidestinos (1 chamada): opções de ida, cada uma com o **menor preço total** da viagem.
2. Para as idas mais baratas: busca as voltas (1 chamada cada) e monta o itinerário completo.
3. Para os itinerários completos mais baratos: consulta as opções de compra (1 chamada cada). Isso traz o
   preço no vendedor, o nome da tarifa (Discount, Basic, Classic…), a mala despachada (incluída ou cobrada) e
   as restrições (não reembolsável, multa de alteração).
4. Em execuções alternadas: duas buscas só de ida (CNF→AMS e Roma→CNF) somadas como **bilhetes separados**,
   sempre sinalizadas com os riscos.

O app divide o saldo mensal da SerpApi pelas execuções que faltam no mês (`buscas_por_mes` no `config.yaml`).
No plano grátis (250/mês ≈ 1 por execução) só o passo 1 roda. Os preços continuam reais, mas a volta e a mala
não são detalhadas. No Starter (1.000/mês ≈ 4 por execução) rodam os passos 1 a 4.

**Regras de confiabilidade:**

- Nenhum preço é inventado ou estimado. Se a fonte não responde, a execução é marcada como falha e o painel mostra o erro.
- Cada tarifa indica se foi **confirmada no vendedor** ou se é **preço do buscador**.
- A bagagem é classificada como *incluída*, *cobrada à parte* (com o valor somado quando a fonte informa) ou *não confirmada*.
- O alerta de preço-alvo (meta **com mala**) só afirma "com mala" quando isso foi confirmado. Caso contrário, avisa para conferir.
- Toda tarifa mostra a data e a hora da consulta (horário de Brasília).
- A falha de uma fonte não interrompe as outras. Uma fonte que fica 9 h sem dados novos gera um alerta (uma única vez por queda).

**Análise de tendência** (`monitor/analysis.py`): teste de Mann-Kendall + inclinação de Theil-Sen sobre as últimas
8 pesquisas. Só classifica como queda ou alta com p < 0,10 **e** uma variação acumulada acima de 2%. Com menos de 6
pesquisas, mostra "coletando dados". Uma oscilação isolada não vira tendência.

**Alertas:**

| Tipo | Quando |
|---|---|
| 🎯 Abaixo do preço-alvo | preço por pessoa com mala ≤ meta (R$ 6.000) |
| 📉 Queda significativa | queda ≥ 5% **e** ≥ R$ 300/pessoa em relação à mediana das 3 pesquisas anteriores |
| 💡 Oportunidade | ≥ 1,5 desvio-padrão e ≥ 5% abaixo da média histórica (exige 8 pesquisas) |
| 🔥 Excepcional | ≥ 2,5 desvios e ≥ 10% abaixo da média, ou 8% abaixo do menor preço já visto |
| 📉 Tendência de queda | o teste estatístico acima indica queda consistente |
| ⚠️ Fonte desatualizada | fonte sem dados novos há 9 h |

Além dos alertas, com `alertas.resumo: cada_pesquisa` o app manda no Telegram um resumo de cada pesquisa: o menor preço, o preço em cada vendedor, os bilhetes separados, a distância até a meta e a tendência. Para desligar, use `desligado`.

O mesmo alerta para a mesma tarifa não se repete por 24 h, a não ser que o preço caia mais 2%.

## 2. Como colocar no ar (cerca de 15 minutos)

1. **Repositório**: suba esta pasta para um repositório no GitHub (branch `main`).
2. **Pages**: *Settings → Pages → Build and deployment → Source: GitHub Actions*.
3. **Secrets**: *Settings → Secrets and variables → Actions → New repository secret*:
   - `SERPAPI_KEY`: chave em <https://serpapi.com/manage-api-key>.
   - `TELEGRAM_BOT_TOKEN`: no Telegram, fale com **@BotFather**, envie `/newbot` e copie o token.
   - `TELEGRAM_CHAT_ID` (opcional): se não for definido, basta mandar `/start` para o seu bot. Na execução
     seguinte, o app identifica o chat sozinho e guarda o id no banco. Para avisar os dois noivos, crie um
     grupo com o bot, mande uma mensagem no grupo e use o id do grupo (começa com `-`).
   - Opcional, para e-mail: `SMTP_HOST` (ex.: `smtp.gmail.com`), `SMTP_PORT` (`465`), `SMTP_USER`,
     `SMTP_PASSWORD` (no Gmail, use uma *senha de app*) e `EMAIL_TO`. Depois, mude `alertas.email` para `true` no `config.yaml`.
   - Opcional: `DUFFEL_TOKEN` (token *live* da Duffel).
4. **Primeira execução**: *Actions → Monitor de passagens → Run workflow*, marcando **test_alert** (você deve
   receber a mensagem de teste no Telegram) e **force**.
5. O painel fica em `https://<seu-usuário>.github.io/<repositório>/`.

A partir daí, o GitHub executa sozinho a cada 12 horas. Os horários do cron estão em UTC e o GitHub pode atrasar
a execução alguns minutos em horários de pico.

## 3. Operação

- **Mudar meta, alertas ou preferências**: edite `config.yaml` direto no GitHub, ou use a aba *Configurações* do painel para gerar o arquivo.
- **Mudar a frequência**: altere `monitoramento.intervalo_horas` **e** o `cron` em `.github/workflows/monitor.yml`.
- **Pausar**: *Actions → Monitor de passagens → ⋯ → Disable workflow*.
- **Histórico**: `data/monitor.db` (SQLite). As tabelas `runs`, `observations`, `alerts`, `source_status` e `logs` registram cada pesquisa (data, horário, companhia, itinerário, escalas, duração e preço).
- **Rodar localmente**:
  ```bash
  pip install -r requirements.txt
  export SERPAPI_KEY=...  TELEGRAM_BOT_TOKEN=...  TELEGRAM_CHAT_ID=...
  python -m monitor run --force      # uma rodada de pesquisa
  python -m monitor status           # resumo no terminal
  python -m monitor export --out site && python -m http.server -d site
  python -m pytest -q tests          # testes (usam respostas sintéticas, sem rede)
  ```
- O GitHub desativa agendamentos em repositórios sem atividade por 60 dias. Como cada execução grava o histórico com um commit, isso não deve acontecer.

## 4. Limitações conhecidas

- **Preço para 2 adultos**: o Google Flights informa o total do grupo (`preco_e_total_do_grupo: true`). Na primeira execução, confira um valor no site. Se aparecer o preço de uma pessoa só, mude a opção para `false`.
- **Custo da mala**: o Google Flights informa algo como "1st checked bag: 1575", sem dizer se o valor é por pessoa, por trecho ou total. Por isso o app não soma esse valor: a tarifa aparece como "mala cobrada à parte, valor não informado" e o texto original fica no painel. Só tarifas com mala incluída contam como "com mala" para a meta.
- **Duffel**: quando há vários aeroportos (FCO,CIA), usa só o primeiro. Valores em outra moeda são convertidos pela taxa do BCE (frankfurter.app).
- O painel é estático e não salva configurações sozinho. As mudanças entram por commit no `config.yaml`.
