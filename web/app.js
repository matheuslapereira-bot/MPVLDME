"use strict";
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const brl = (v) => v == null ? "—" : "R$ " + Math.round(v).toLocaleString("pt-BR");
const pct = (v) => v == null ? "—" : (v > 0 ? "+" : "") + v.toFixed(1).replace(".", ",") + "%";
const dt = (iso) => iso ? new Date(iso).toLocaleString("pt-BR", { timeZone: "America/Sao_Paulo", day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" }) : "—";
const ago = (iso) => { if (!iso) return ""; const h = (Date.now() - new Date(iso)) / 36e5; return h < 1 ? `há ${Math.round(h * 60)} min` : h < 48 ? `há ${h.toFixed(1).replace(".", ",")} h` : `há ${Math.round(h / 24)} dias`; };
const hm = (m) => m ? `${Math.floor(m / 60)}h${String(m % 60).padStart(2, "0")}` : "?";
const TREND = { queda: ["📉 Queda", "good"], alta: ["📈 Alta", "bad"], estavel: ["➖ Estável", ""], oscilando: ["〰️ Oscilando", "warn"], dados_insuficientes: ["⏳ Coletando dados", ""] };
const ALERT_COLOR = { abaixo_do_alvo: "var(--good)", tarifa_excepcional: "var(--good)", oportunidade: "var(--brand)", queda_significativa: "var(--brand)", tendencia_queda: "var(--brand)", fonte_desatualizada: "var(--warn)" };
const PALETTE = ["#0b6bcb", "#12805c", "#c4320a", "#7a5af8", "#b54708", "#0e9384", "#dd2590", "#667085"];
let DATA = null; const charts = {};

document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll(".tab").forEach((x) => x.classList.toggle("active", x === b));
  document.querySelectorAll(".panel").forEach((p) => p.classList.toggle("active", p.id === "tab-" + b.dataset.tab));
}));

async function load() {
  try {
    const r = await fetch("data.json?_=" + Date.now());
    if (!r.ok) throw new Error("HTTP " + r.status);
    DATA = await r.json();
  } catch (e) {
    $("#status-pill").textContent = "sem dados"; $("#status-pill").className = "pill bad";
    $("#empty").classList.remove("hidden"); $("#empty").textContent = "Não foi possível carregar data.json (" + e.message + ").";
    return;
  }
  render();
}

function render() {
  const d = DATA, cfg = d.config, st = d.status;
  const legs = cfg.viagem.trechos;
  $("#trip-name").textContent = cfg.viagem.nome || "Monitor de passagens";
  $("#trip-route").textContent = legs.map((l) => `${l.origem} → ${l.destino} em ${l.data.split("-").reverse().join("/")}`).join(" · ") + ` · ${cfg.viagem.adultos} adultos`;
  const pill = $("#status-pill");
  pill.textContent = st.ativo ? "● monitorando" : "● parado"; pill.className = "pill " + (st.ativo ? "ok" : "bad");
  $("#gen").textContent = "Painel gerado em " + dt(d.gerado_em) + ".";
  const lr = st.ultima_execucao;
  $("#k-status").textContent = st.ativo ? "Ativo" : "Sem execuções recentes";
  $("#k-status-sub").textContent = lr ? `última execução: ${lr.status} · ${lr.message || ""}` : "nenhuma execução ainda";
  $("#k-last").textContent = dt(st.ultima_atualizacao); $("#k-last-sub").textContent = ago(st.ultima_atualizacao) + ` · SerpApi: ${st.buscas_serpapi_mes}/${st.limite_serpapi_mes} buscas no mês`;
  $("#k-next").textContent = dt(st.proxima_execucao); $("#k-interval").textContent = cfg.monitoramento.intervalo_horas;

  const fares = d.ultima_pesquisa || [];
  if (!fares.length) { $("#empty").classList.remove("hidden"); $("#empty").innerHTML = "Ainda não há tarifas coletadas. Assim que a primeira pesquisa rodar com a chave da SerpApi configurada, os preços aparecem aqui."; }
  const withBag = fares.filter((f) => f.bagagem === "incluida" || (f.bagagem === "cobrada_a_parte" && f.preco_mala_pp > f.preco_pp));
  const bestBag = withBag.filter((f) => !f.bilhetes_separados)[0];
  const best = fares.filter((f) => f.tipo === "multidestinos")[0];
  const target = cfg.precos_alvo.por_pessoa_com_mala;
  if (bestBag) {
    $("#k-best").textContent = brl(bestBag.preco_mala_pp);
    $("#k-best-sub").innerHTML = `${esc(bestBag.companhias.join(", "))} ${bestBag.tarifa ? "· " + esc(bestBag.tarifa) : ""} · meta ${brl(target)} ${bestBag.preco_mala_pp <= target ? '<span class="tag good">abaixo da meta</span>' : `<span class="tag">faltam ${brl(bestBag.preco_mala_pp - target)}</span>`}`;
  } else if (best) {
    $("#k-best").textContent = brl(best.preco_pp);
    $("#k-best-sub").innerHTML = `${esc(best.companhias.join(", "))} · <span class="tag warn">mala não confirmada</span> · meta ${brl(target)}`;
  }
  // tendência
  $("#trend-list").innerHTML = Object.entries(d.series).map(([k, s]) => {
    const [lbl, cls] = TREND[s.tendencia.status] || [s.tendencia.status, ""];
    return `<div class="trend"><div><b>${esc(s.nome)}</b><br><span class="muted small">${esc(s.tendencia.texto)}</span></div><div class="num"><span class="tag ${cls}">${lbl}</span><br><span class="small">${brl(s.estatisticas.atual)} <span class="${(s.estatisticas.variacao_pct || 0) > 0 ? "up" : "down"}">${pct(s.estatisticas.variacao_pct)}</span></span></div></div>`;
  }).join("") || '<p class="muted">Sem dados ainda.</p>';
  // oportunidades
  const opps = (d.alertas || []).filter((a) => ["abaixo_do_alvo", "oportunidade", "tarifa_excepcional"].includes(a.type)).slice(0, 5);
  const oppSeries = Object.values(d.series).filter((s) => s.oportunidade && s.oportunidade.nivel);
  $("#opp-list").innerHTML = (oppSeries.map((s) => `<div class="alert" style="border-color:var(--good)"><b>${esc(s.nome)}: ${s.oportunidade.nivel}</b><br><span class="small">${esc(s.oportunidade.motivo)}</span></div>`).join("") +
    opps.map((a) => `<div class="alert" style="border-color:${ALERT_COLOR[a.type]}"><b>${esc(a.title)}</b><br><span class="muted small">${dt(a.created_at)}</span></div>`).join("")) ||
    `<p class="muted">Nenhuma oportunidade por enquanto. ${Object.values(d.series)[0] ? esc(Object.values(d.series)[0].oportunidade.motivo || "") : ""}</p>`;
  $("#best-list").innerHTML = fares.filter((f) => f.tipo === "multidestinos" || f.tipo === "bilhetes_separados").slice(0, 4).map(fareCard).join("") || '<p class="muted">Sem tarifas.</p>';
  lineChart("chart-main", Object.fromEntries(Object.entries(d.series).filter(([k]) => k === "multidestinos" || k === "bilhetes_separados")), target);
  renderPrices(); renderAlerts(); renderConfig(); renderSources();
}

function fareCard(f) {
  const tags = [];
  tags.push(f.validado ? '<span class="tag good">✓ confirmado no vendedor</span>' : '<span class="tag warn">preço do buscador</span>');
  tags.push(`<span class="tag ${f.bagagem === "incluida" ? "good" : "warn"}">${esc(f.bagagem_nota)}</span>`);
  if (f.tarifa) tags.push(`<span class="tag">tarifa ${esc(f.tarifa)}</span>`);
  if (f.bilhetes_separados) tags.push('<span class="tag bad">bilhetes separados</span>');
  if (!f.completo) tags.push('<span class="tag">volta a escolher</span>');
  f.restricoes.forEach((r) => tags.push(`<span class="tag bad">${esc(r)}</span>`));
  const legs = f.trechos.map((l) => `<div><b>${l.sentido}</b> ${esc(l.rota)} · ${esc(l.partida)} → ${esc(l.chegada)} · ${l.escalas} escala(s) (${esc(l.conexoes)}) · ${l.duracao} · <span class="muted">${esc(l.voos)}</span></div>`).join("");
  const risks = f.riscos.length ? `<details class="small"><summary>Riscos</summary><ul>${f.riscos.map((r) => `<li>${esc(r)}</li>`).join("")}</ul></details>` : "";
  return `<div class="fare"><div class="fare-head"><div><b>${esc(f.companhias.join(" + "))}</b> <span class="muted small">· ${esc(f.tipo_nome)} · ${esc(f.fonte)}${f.vendedor ? " · vende: " + esc(f.vendedor) : ""}</span></div>
    <div class="num"><span class="price">${brl(f.preco_mala_pp)}</span><span class="muted small">/pessoa</span><br><span class="muted small">${brl(f.preco_total)} total ${f.preco_mala_pp > f.preco_pp ? "+ mala" : ""}</span></div></div>
    <div class="legs">${legs}</div><div>${tags.join("")}</div>${risks}
    <div class="small muted">${esc(f.validacao || "")} · ${dt(f.observado_em)} ${f.link ? `· <a href="${esc(f.link)}" target="_blank" rel="noopener">ver / comprar</a>` : ""}</div></div>`;
}

function lineChart(id, seriesObj, target) {
  if (!window.Chart) return;
  const entries = Object.entries(seriesObj);
  const times = [...new Set(entries.flatMap(([, s]) => s.pontos.map((p) => p.t)))].sort();
  const datasets = entries.map(([k, s], i) => {
    const m = new Map(s.pontos.map((p) => [p.t, p.v]));
    return { label: s.nome, data: times.map((t) => m.get(t) ?? null), borderColor: PALETTE[i % PALETTE.length], backgroundColor: PALETTE[i % PALETTE.length], spanGaps: true, tension: .25, pointRadius: 2 };
  });
  if (target) datasets.push({ label: "Meta", data: times.map(() => target), borderColor: "#12805c", borderDash: [6, 4], pointRadius: 0 });
  charts[id]?.destroy();
  charts[id] = new Chart(document.getElementById(id), {
    type: "line", data: { labels: times.map((t) => new Date(t).toLocaleString("pt-BR", { timeZone: "America/Sao_Paulo", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" })), datasets },
    options: { responsive: true, maintainAspectRatio: false, interaction: { mode: "index", intersect: false },
      plugins: { tooltip: { callbacks: { label: (c) => `${c.dataset.label}: ${brl(c.parsed.y)}` } } },
      scales: { y: { ticks: { callback: (v) => brl(v) } }, x: { ticks: { maxTicksLimit: 8 } } } },
  });
}

function statsTable(obj) {
  const rows = Object.values(obj).map((s) => { const e = s.estatisticas; return `<tr><td>${esc(s.nome)}</td><td class="num"><b>${brl(e.atual)}</b></td><td class="num">${brl(e.minimo)}</td><td class="num">${brl(e.media)}</td><td class="num">${brl(e.maximo)}</td><td class="num ${(e.variacao_pct || 0) > 0 ? "up" : "down"}">${pct(e.variacao_pct)}</td><td>${(TREND[s.tendencia.status] || [""])[0]}</td><td class="num">${e.observacoes}</td></tr>`; }).join("");
  return `<thead><tr><th>Itinerário</th><th class="num">Atual</th><th class="num">Mínimo</th><th class="num">Média</th><th class="num">Máximo</th><th class="num">vs. anterior</th><th>Tendência</th><th class="num">Pesquisas</th></tr></thead><tbody>${rows || '<tr><td colspan="8" class="muted">Sem dados.</td></tr>'}</tbody>`;
}

function renderPrices() {
  const d = DATA;
  $("#stats-table").innerHTML = statsTable(d.series);
  $("#airline-table").innerHTML = statsTable(d.companhias);
  lineChart("chart-airlines", d.companhias);
  lineChart("chart-legs", Object.fromEntries(Object.entries(d.series).filter(([k]) => k === "ida" || k === "volta")));
  lineChart("chart-conn", d.conexoes);
  $("#conn-note").textContent = d.conexoes["diretos"] ? "" : "Nenhum voo direto encontrado para este itinerário (não há voo direto CNF→AMS nem FCO→CNF).";
  const fares = d.ultima_pesquisa || [];
  const fill = (sel, vals) => { const el = $(sel); vals.forEach((v) => { if (![...el.options].some((o) => o.value === v)) el.add(new Option(v, v)); }); };
  fill("#f-kind", [...new Set(fares.map((f) => f.tipo_nome))]);
  fill("#f-airline", [...new Set(fares.flatMap((f) => f.companhias))].sort());
  const apply = () => {
    const kind = $("#f-kind").value, al = $("#f-airline").value, price = +$("#f-price").value || Infinity;
    const stops = $("#f-stops").value === "" ? Infinity : +$("#f-stops").value, dur = (+$("#f-dur").value || Infinity) * 60;
    const list = fares.filter((f) => (!kind || f.tipo_nome === kind) && (!al || f.companhias.includes(al)) && f.preco_mala_pp <= price &&
      Math.max(f.escalas_ida ?? 0, f.escalas_volta ?? 0) <= stops && Math.max(f.duracao_ida ?? 0, f.duracao_volta ?? 0) <= dur &&
      (!$("#f-bag").checked || f.bagagem === "incluida" || f.preco_mala_pp > f.preco_pp) && (!$("#f-valid").checked || f.validado));
    $("#fare-list").innerHTML = list.map(fareCard).join("") || '<p class="muted">Nenhuma tarifa com esses filtros.</p>';
  };
  document.querySelectorAll(".filters input, .filters select").forEach((el) => { el.oninput = apply; el.onchange = apply; });
  apply();
}

function renderAlerts() {
  const list = DATA.alertas || [];
  const recent = list.filter((a) => (Date.now() - new Date(a.created_at)) < 864e5).length;
  $("#alert-count").textContent = recent || "";
  $("#alert-list").innerHTML = list.map((a) => {
    const ch = Object.entries(a.delivery || {}).map(([k, v]) => `<span class="tag ${v === "enviado" ? "good" : "warn"}">${esc(k)}: ${esc(v)}</span>`).join("");
    return `<div class="alert" style="border-color:${ALERT_COLOR[a.type] || "var(--brand)"}"><b>${esc(a.title)}</b> <span class="muted small">${dt(a.created_at)}</span><div>${ch}</div><pre>${esc(a.body)}</pre></div>`;
  }).join("") || '<p class="muted">Nenhum alerta ainda.</p>';
}

function repoInfo() {
  const m = location.hostname.match(/^([^.]+)\.github\.io$/);
  const repo = location.pathname.split("/").filter(Boolean)[0];
  return m && repo ? `https://github.com/${m[1]}/${repo}` : null;
}

function renderConfig() {
  const c = DATA.config, f = $("#cfg-form");
  const set = (n, v) => { const el = f.elements[n]; if (el.type === "checkbox") el.checked = !!v; else el.value = v ?? ""; };
  set("alvo", c.precos_alvo.por_pessoa_com_mala); set("teto", c.precos_alvo.teto_por_pessoa);
  set("telegram", c.alertas.telegram); set("email", c.alertas.email);
  set("queda_pct", c.alertas.queda_significativa_pct); set("queda_min", c.alertas.queda_significativa_min_reais); set("repetir", c.alertas.repetir_mesmo_alerta_apos_horas);
  set("intervalo", c.monitoramento.intervalo_horas); set("buscas", c.monitoramento.serpapi.buscas_por_mes);
  set("escalas", c.preferencias.max_escalas); set("duracao", c.preferencias.duracao_max_horas);
  set("pref", (c.preferencias.companhias_preferidas || []).join(", ")); set("evitar", (c.preferencias.companhias_evitar || []).join(", "));
  const repo = repoInfo();
  if (repo) $("#cfg-edit").href = repo + "/edit/main/config.yaml"; else $("#cfg-edit").classList.add("hidden");
  $("#cfg-gen").onclick = (e) => {
    e.preventDefault();
    const n = (k) => Number(f.elements[k].value), codes = (k) => f.elements[k].value.split(",").map((s) => s.trim().toUpperCase()).filter(Boolean);
    const cfg = structuredClone(c);
    cfg.precos_alvo.por_pessoa_com_mala = n("alvo"); cfg.precos_alvo.teto_por_pessoa = n("teto");
    cfg.alertas.telegram = f.elements.telegram.checked; cfg.alertas.email = f.elements.email.checked;
    cfg.alertas.queda_significativa_pct = n("queda_pct"); cfg.alertas.queda_significativa_min_reais = n("queda_min"); cfg.alertas.repetir_mesmo_alerta_apos_horas = n("repetir");
    cfg.monitoramento.intervalo_horas = n("intervalo"); cfg.monitoramento.serpapi.buscas_por_mes = n("buscas");
    cfg.preferencias.max_escalas = n("escalas"); cfg.preferencias.duracao_max_horas = n("duracao");
    cfg.preferencias.companhias_preferidas = codes("pref"); cfg.preferencias.companhias_evitar = codes("evitar");
    $("#cfg-out").textContent = toYaml(cfg).trimStart() + "\n"; $("#cfg-out").classList.remove("hidden");
  };
  $("#cfg-copy").onclick = async (e) => { e.preventDefault(); if ($("#cfg-out").classList.contains("hidden")) $("#cfg-gen").click(); await navigator.clipboard.writeText($("#cfg-out").textContent); $("#cfg-copy").textContent = "Copiado!"; };
}

function toYaml(v, ind = "") {
  const scalar = (x) => typeof x === "string" ? (/^[\w.\-]+$/.test(x) && !/^\d/.test(x) ? x : JSON.stringify(x)) : x === null ? "null" : String(x);
  if (Array.isArray(v)) {
    if (v.every((x) => typeof x !== "object")) return "[" + v.map(scalar).join(", ") + "]";
    return v.map((x) => "\n" + ind + "- " + toYaml(x, ind + "  ").replace(/^\n\s*/, "")).join("");
  }
  if (v && typeof v === "object") return Object.entries(v).map(([k, x]) => "\n" + ind + k + ":" + (x && typeof x === "object" && !(Array.isArray(x) && x.every((y) => typeof y !== "object")) ? toYaml(x, ind + "  ") : " " + toYaml(x, ind))).join("");
  return scalar(v);
}

function renderSources() {
  const d = DATA;
  const known = { google_flights: "Google Flights (via SerpApi)", duffel: "Duffel (ofertas diretas das companhias)" };
  const rows = d.fontes.map((s) => `<tr><td>${esc(known[s.source] || s.source)}</td><td>${s.consecutive_failures ? `<span class="tag bad">falhando (${s.consecutive_failures}x)</span>` : '<span class="tag good">ok</span>'}</td><td>${dt(s.last_success)} <span class="muted small">${ago(s.last_success)}</span></td><td class="small">${esc(s.last_error || "")}</td></tr>`).join("");
  $("#source-list").innerHTML = `<div class="table-wrap"><table><thead><tr><th>Fonte</th><th>Situação</th><th>Último dado novo</th><th>Último erro</th></tr></thead><tbody>${rows || '<tr><td colspan="4" class="muted">Nenhuma fonte executada ainda.</td></tr>'}</tbody></table></div>
  <p class="muted small">Skyscanner e Kayak só oferecem API a parceiros comerciais; a TAP não tem API pública. O Google Flights compara essas companhias e cada tarifa traz o link para conferir no vendedor.</p>`;
  $("#runs-table").innerHTML = `<thead><tr><th>#</th><th>Início</th><th>Status</th><th class="num">Chamadas</th><th class="num">Tarifas</th><th>Mensagem</th></tr></thead><tbody>` +
    d.execucoes.slice(0, 60).map((r) => `<tr><td>${r.id}</td><td>${dt(r.started_at)}</td><td><span class="tag ${r.status === "ok" ? "good" : r.status === "parcial" ? "warn" : "bad"}">${esc(r.status)}</span></td><td class="num">${r.api_calls}</td><td class="num">${r.found}</td><td class="small">${esc(r.message || "")}</td></tr>`).join("") + "</tbody>";
  $("#log-list").innerHTML = d.logs.map((l) => `<div>${dt(l.at)} [${esc(l.level)}] ${esc(l.message)}</div>`).join("") || '<p class="muted">Sem registros.</p>';
}

load();
setInterval(load, 10 * 60 * 1000);
