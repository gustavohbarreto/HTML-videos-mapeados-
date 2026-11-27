"use strict";

const $ = (query, root = document) => root.querySelector(query);
const $$ = (query, root = document) => [...root.querySelectorAll(query)];
const labels = {
  initial: "Frame inicial", peak: "Frame intermediário", final: "Frame final",
  video: "Prompt mestre de vídeo", selection: "Seleção dos frames",
  grid: "Grade dos quadros", skill: "Protocolo da skill",
};
const roles = ["initial", "peak", "final", "video"];
const title = {initial: "Prompt de imagem 01 — Frame inicial", peak: "Prompt de imagem 02 — Frame intermediário",
  final: "Prompt de imagem 03 — Frame final", video: "Prompt mestre — Reconstrução audiovisual"};
const stageList = ["Propriedades e timestamps", "Medições de movimento e luz", "Níveis de áudio",
  "Consolidação das evidências", "Extração de referências", "Grade cronológica", "Prompts preliminares", "Auditoria técnica"];
const stages = [/formato/, /mudanças visuais/, /áudio/, /evidências computacionais/, /resolução original/,
  /grade cronológica/, /prompts preliminares/, /restrições técnicas/];
const busy = (item) => ["queued", "running"].includes(item?.status);
const escape = (value) => String(value ?? "").replace(/[&<>"']/g, (char) =>
  ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[char]));
const localDate = (value) => value ? new Date(value).toLocaleString("pt-BR") : "Versão original";
const size = (bytes) => new Intl.NumberFormat("pt-BR", {maximumFractionDigits: 1}).format(bytes / 1048576) + " MB";
const roleButtons = (values) => values.map((key) => `<option value="${key}">${escape(title[key] || labels[key])}</option>`).join("");
const active = (key) => project?.prompts[key]?.versions.find((item) => item.number === project.prompts[key].active);
const base = (item = project) => "/api/projects/" + item.id;
const asset = (path) => base() + "/asset/" + path;
const stamp = (item) => `#${String(item.index).padStart(4, "0")} · ${item.time} s`;
const currentRoles = () => roles.filter((role) => active(role));

let project = null;
let runtime = null;
let toastTimer, pollTimer, sourceSignature, characterSignature;
let uploading = false;
let frameView = [], framePosition = 0, timelineFrame = null;
let reviewContext = null;
let dialogName = "";

async function request(path, method = "GET", body) {
  const options = {method, headers: {"X-Studio-Request": "1"}};
  if (body !== undefined) {
    options.headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }
  const response = await fetch(path, options);
  const data = await response.json();
  if (response.status === 401 && path !== "/api/session" && path !== "/api/status") showAccess(false);
  if (!response.ok) throw new Error(data.error || "A operação não foi concluída.");
  return data;
}

function notify(message) {
  const element = $("#toast");
  element.hidden = false;
  element.textContent = message;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { element.hidden = true; }, 5000);
}

const primaryActions = new Set(["remeasure", "confirm-frame", "copy-prompt", "correct", "external", "save-intent"]);

function button(label, action, data = "", kind = "ghost") {
  const tone = primaryActions.has(action) && ["ghost", "secondary"].includes(kind) ? "primary" : kind;
  return `<button class="button ${tone}" type="button" data-action="${action}" ${data}>${label}</button>`;
}

function download(label, path, separator = "?") {
  return `<a class="button ghost" href="${asset(path)}${separator}download=1" download>${label}</a>`;
}

function browserStorage(method, ...args) {
  try { return window.localStorage[method](...args); }
  catch { return null; }
}

function lastProjectKey() {
  const workspace = runtime?.workspace;
  return workspace && workspace !== "local" ? "studio:last-project:" + workspace : "studio:last-project";
}

function display(item, full = true, persist = true) {
  const changedProject = item?.id !== project?.id;
  project = item;
  if (persist && project) browserStorage("setItem", lastProjectKey(), project.id);
  else if (persist) browserStorage("removeItem", lastProjectKey());
  if (changedProject) $("#desired-changes").value = project?.intent || "";
  $("#project-label").textContent = project?.name || "Novo projeto";
  if (full) {
    renderFiles();
    renderExtraReferences();
    renderResults();
  }
  renderProgress();
  clearTimeout(pollTimer);
  if (busy(project)) pollTimer = setTimeout(poll, 450);
}

async function poll() {
  const id = project?.id;
  if (!id) return;
  try {
    const updated = await request(base());
    if (project?.id === id) display(updated, !busy(updated));
  } catch (error) {
    notify(error.message);
    if (project?.id === id) pollTimer = setTimeout(poll, 1600);
  }
}

function renderFiles() {
  const source = project?.source;
  const key = (project?.id || "") + (source?.id || "") + (project?.analysis ? ":analyzed" : "");
  if (key !== sourceSignature) {
    sourceSignature = key;
    const host = $("#source-content");
    if (!source) {
      host.innerHTML = `<div class="dropzone" id="video-drop">
        <div class="upload-icon" aria-hidden="true">↑</div>
        <strong>Arraste seu vídeo aqui</strong>
        <p>MP4, MOV, WebM e outros formatos compatíveis</p>
        ${button("Selecionar vídeo", "pick-video", "", "secondary")}
        <p>Até 512 MB · 10 min</p>
      </div>`;
    } else {
      host.innerHTML = `<div id="video-drop">
        <video id="source-player" src="${asset("source")}" controls preload="metadata" playsinline aria-label="Reprodutor do vídeo fonte"></video>
        <div class="file-strip"><div><strong>${escape(source.name)}</strong><small>${size(source.size)}</small></div>
        <div class="actions">${button("Substituir", "pick-video")}
        ${!project.analysis ? button("Remover", "remove-video", "", "ghost danger") : ""}</div></div>
        <p id="playback-error" class="error" hidden></p></div>`;
      $("#source-player").addEventListener("error", (event) => {
        const player = event.currentTarget;
        if (!player.dataset.fallback) {
          player.dataset.fallback = "1";
          player.src = asset("playback");
        } else {
          const problem = $("#playback-error");
          problem.hidden = false;
          problem.textContent = "O navegador não conseguiu reproduzir a prévia. Se o FFmpeg aceitar o arquivo, você ainda pode analisá-lo.";
        }
      });
    }
  }
  const character = project?.character;
  const charKey = (project?.id || "") + (character?.id || "");
  if (charKey !== characterSignature) {
    characterSignature = charKey;
    $("#character-content").innerHTML = character ?
      `<div>${attachmentImage(character, "character", "character-preview")}
      <h3>${escape(character.name)}</h3><p class="muted">${character.width} × ${character.height}${character.size ? " · " + size(character.size) : ""}</p>
      <div class="actions">${button("Ampliar referência", "attachment", 'data-path="character"')}
      ${download("Baixar referência", "character")}
      ${button("Trocar", "pick-character")}${button("Remover", "remove-character")}</div></div>` :
      `<button class="character-drop" type="button" data-action="pick-character"><span aria-hidden="true">＋</span> Adicionar imagem <small class="muted">(opcional)</small></button>
      <p class="character-format">PNG, JPEG ou WebP · Até 20 MB</p>`;
  }
}

function attachmentImage(item, path, className = "reference-preview") {
  return `<img class="${className}" loading="lazy" src="${asset(path)}" alt="${escape(item.name)}">`;
}

function renderExtraReferences() {
  const items = project?.extra_references || [];
  $("#extra-references").innerHTML = `<div class="actions result-section">
    ${button("Adicionar referências complementares", "pick-references")}</div>
    ${items.map((item) => `<div class="supplement">${attachmentImage(item, "reference/" + item.id)}
      <div><h3>${escape(item.name)}</h3><p class="muted">${item.width} × ${item.height}${item.size ? " · " + size(item.size) : ""}</p>
      <div class="actions">${button("Ampliar", "attachment", `data-path="reference/${item.id}"`)}
      ${download("Baixar referência", "reference/" + item.id)}
      ${button("Remover", "remove-reference", `data-id="${item.id}"`)}
      ${continuityButton(item)}</div></div></div>`).join("")}`;
}

function continuityButton(item) {
  if (item.kind !== "image") return "";
  const assigned = (project.continuity_refs || []).includes(item.id);
  const selected = assigned && (project.continuity_identities?.[item.id] ?? null) === (project.character?.id ?? null);
  return `${selected ? '<span class="continuity-mark">Continuidade aprovada</span>' : ""}
    ${button(selected ? "Retirar da continuidade" : assigned ? "Revalidar para a identidade atual" : "Aprovar para continuidade", "continuity-reference",
      `data-id="${item.id}" data-approve="${!selected}"`, selected ? "ghost" : "secondary")}`;
}

function continuityImages() {
  const byId = new Map([
    ...(project.extra_references || []).map((item) => [item.id, {...item, path: "reference/" + item.id}]),
    ...(project.comparisons || []).map((item) => [item.id, {...item, path: "comparison/" + item.id}]),
  ]);
  return (project.continuity_refs || [])
    .filter((id) => (project.continuity_identities?.[id] ?? null) === (project.character?.id ?? null))
    .map((id) => byId.get(id)).filter(Boolean);
}

function renderProgress() {
  const complete = project?.status === "complete";
  const stage = project?.stage || "";
  const index = complete ? stageList.length : stages.findIndex((regex) => regex.test(stage));
  $("#process-subtitle").textContent = uploading ? "Recebendo arquivo" :
    complete ? "Análise técnica local concluída" : project?.status === "cancelled" ? "Análise cancelada" :
    stage && busy(project) ? stage : project?.source ? "Pronto para analisar" : "Aguardando vídeo";
  const rows = stageList.map((label, i) => {
    const state = i < index ? "complete" : i === index ? "current" : "";
    return `<li class="${state}"><span aria-hidden="true">${state === "complete" ? "✓" : state === "current" ? "●" : "○"}</span>${label}</li>`;
  }).join("");
  const progress = project?.progress;
  const stopped = ["cancelled", "interrupted", "failed"].includes(project?.status);
  $("#progress-state").innerHTML = `<ol class="process-steps">${rows}</ol>
    ${progress ? `<progress aria-label="Quadros medidos" value="${progress.done}" max="${progress.total}"></progress>
      <p class="muted">${progress.done} de ${progress.total} quadros medidos</p>` : ""}
    ${project?.error ? `<p class="error">${escape(stage)}. ${escape(project.error)}</p>` : ""}
    ${busy(project) ? button("Cancelar análise", "cancel") : ""}
    ${stopped ? '<p class="muted">Tente novamente para retomar etapas salvas.</p>' : ""}`;
  $("#desired-changes").disabled = !project || busy(project);
  $('[data-action="save-intent"]').disabled = !project || busy(project);
  const analyze = $("#analyze");
  analyze.disabled = !project?.source || uploading || busy(project) || complete || runtime?.ffmpeg === false;
  analyze.textContent = complete ? "✓ Análise concluída" : stopped ? "↻ Retomar análise" : "▸ Analisar vídeo";
  for (const item of $$("[data-step]")) {
    const selected = item.dataset.step === (complete ? "analysis" : "upload");
    if (selected) item.setAttribute("aria-current", "step");
    else item.removeAttribute("aria-current");
  }
}

function metric(label, value) {
  return `<div class="metric"><dt>${label}</dt><dd>${escape(value ?? "Indisponível")}</dd></div>`;
}

function frameCard(index, role = "", sequence = 0) {
  const frame = project.references[index];
  const confirmed = project.confirmed_references?.[role] === index;
  const caption = confirmed ? "Confirmado pelo usuário." : {
    initial: "Primeiro quadro do vídeo decodificado.", final: "Último quadro do vídeo decodificado.",
    peak: (project.analysis.candidates?.find((candidate) => candidate.index === index)?.basis ||
      "Estimativa computacional da análise anterior.") + " Confirmação visual pendente."
  }[role] || "";
  return `<article class="frame-card">
    <button type="button" class="frame-zoom" data-action="view" data-index="${index}" aria-label="Ampliar quadro ${index}">
      <img loading="lazy" src="${asset("thumb/" + index)}" alt="Quadro ${index} da gravação">
    </button><div class="frame-info"><h3>${role ? labels[role] : "Quadro " + sequence}</h3>
      <p>${escape(stamp(frame))}${role ? ` · ${project.analysis.meta.width} × ${project.analysis.meta.height}` : ""}</p>
      ${caption ? `<p class="caption">${escape(caption)}</p>` : ""}
      <div class="actions">${download("↓ PNG", "frame/" + index)}
      ${role ? button("Substituir", "replace-frame", `data-role="${role}" data-index="${index}"`) : ""}
      ${role && !confirmed ? button("Confirmar", "confirm-frame", `data-role="${role}" data-index="${index}"`) : ""}
      ${role ? button("Copiar prompt", "copy-prompt", `data-role="${role}"${project.stale.includes(role) ? " disabled" : ""}`) : ""}</div>
    </div></article>`;
}

const sharedFields = {
  identity: "Identidade e características permanentes", pigmentation: "Pigmentação e subtom intrínsecos",
  materials: "Cores intrínsecas dos materiais", lighting: "Luz ambiente e direção aparente",
  camera: "Condições fotográficas", exposure: "Variações reais de exposição",
  orientation: "Mudanças de orientação", shadows: "Distribuição das sombras",
};
const regions = {
  head: "Cabeça", face: "Rosto", visible_left: "Lado esquerdo visível", visible_right: "Lado direito visível",
  lit: "Região iluminada", shadow: "Região sombreada", forehead: "Testa", cheek: "Bochecha", nose: "Nariz",
  eyes: "Olhos e órbitas", chin: "Sob o queixo", hair: "Cabelo", neck: "Pescoço", shoulder: "Ombros",
  clothing: "Vestimenta", background: "Fundo adjacente", reflection: "Superfície refletora",
};
const photoStates = {pending: "Pendente", estimated: "Estimativa", observed: "Observação verificada"};
const photoOptions = (labels, selected) => Object.entries(labels).map(([value, label]) =>
  `<option value="${value}" ${selected === value ? "selected" : ""}>${escape(label)}</option>`).join("");

function photometryPanel() {
  const photo = project.photometry || {};
  const approvals = continuityImages();
  return `<section class="panel result-section" id="photometry">
    <div class="section-heading"><div><h2>Consistência fotográfica</h2>
    <p>Contexto compartilhado por todas as versões novas deste projeto.</p></div>
    <div class="actions">${button("Editar contexto", "edit-photo-shared", "", "secondary")}
    ${button("Registrar região", "edit-photo-region")}</div></div>
    <ul class="photo-authority"><li>Frame original · cenário, pose, perspectiva e luz do instante.</li>
    <li>Referência oficial · identidade, anatomia, pigmentação e cores intrínsecas.</li>
    <li>Reconstrução aprovada · apoio à continuidade de identidade e materiais.</li></ul>
    <p class="photometry-status">Estado do contexto · ${escape(photoStates[photo.shared?.status || "pending"])}</p>
    ${photo.shared?.status === "observed" && photo.character_id && photo.character_id !== project.character?.id
      ? '<p class="muted">As notas de identidade serão reavaliadas para a referência oficial atual.</p>' : ""}
    ${approvals.length ? `<div class="compare-assets photometry-assets">${approvals.map((item) =>
      `<figure>${attachmentImage(item, item.path)}<figcaption>${escape(item.name)} · continuidade aprovada</figcaption></figure>`).join("")}</div>`
      : '<p class="muted">Você pode aprovar uma comparação ou referência complementar como apoio à continuidade.</p>'}
    <div id="photo-rows">${(photo.regions || []).map((item) => `<article class="rule-row">
      <strong>#${item.frame} · ${escape(item.time)} s · ${regions[item.region]}</strong>
      <p>${photoStates[item.status]} ${item.note ? "· " + escape(item.note) : ""}</p>
      ${item.measurement ? `<p class="muted">Medição direta de luma codificada · ${item.measurement.encoded_luma_mean}/255
        · dispersão ${item.measurement.encoded_luma_spread}/255 · ${item.measurement.pixel_count} pixels</p>` : ""}
      ${button("Editar região", "edit-photo-region", `data-frame="${item.frame}" data-region="${item.region}"`)}</article>`).join("")}</div>
  </section>`;
}

function photoRegionEditor(frame, region) {
  const current = (project.photometry?.regions || []).find((item) => item.frame === frame && item.region === region);
  const choices = [...new Set([...roles.slice(0, 3).map((role) => project.selection[role]), frame])];
  modal("photo-region", "Região fotométrica", `<p class="muted">Escolha a região vista na fotografia. O retângulo opcional mede pixels do frame.
    Luma da imagem não determina pigmentação nem direção física da luz.</p>
    <label for="photo-frame">Quadro</label><select id="photo-frame">
      ${choices.map((index) => `<option value="${index}" ${index === frame ? "selected" : ""}>#${index}</option>`).join("")}</select>
    <img id="photo-frame-preview" class="photo-region-preview" src="${asset("thumb/" + frame)}" alt="Quadro selecionado">
    <label for="photo-region">Região</label><select id="photo-region">${photoOptions(regions, region)}</select>
    <label for="photo-status">Estado</label><select id="photo-status">${photoOptions(photoStates, current?.status || "pending")}</select>
    <label for="photo-note">Descrição visual</label><textarea id="photo-note" rows="3" maxlength="2400">${escape(current?.note)}</textarea>
    <p class="muted">Retângulo opcional, normalizado de 0 a 1 a partir do canto superior esquerdo.</p>
    <div class="photo-coordinate">${["X", "Y", "Largura", "Altura"].map((label, i) =>
      `<div><label for="photo-c${i}">${label}</label><input type="number" min="0" max="1" step="any" id="photo-c${i}" value="${current?.bounds?.[i] ?? ""}"></div>`).join("")}</div>
    <div class="actions">${button("Salvar região", "save-photo-region",
      current ? `data-frame="${frame}" data-region="${region}"` : "", "primary")}
    ${current ? button("Remover região", "remove-photo-region", `data-frame="${frame}" data-region="${region}"`, "ghost danger") : ""}</div>`);
  $("#photo-frame").addEventListener("change", (event) => {
    $("#photo-frame-preview").src = asset("thumb/" + event.target.value);
  });
}

function renderResults() {
  const root = $("#results");
  if (!project?.analysis) {
    root.innerHTML = "";
    return;
  }
  const oldTargets = $("#review-target") ? selected("#review-target") : [];
  const previous = Object.fromEntries(["review-message", "proposal-text"].map((id) => [id, $("#" + id)?.value || ""]));
  const open = $$("details[open]", root).map((item) => item.id).filter(Boolean);
  const {meta, cuts, basis, limits, audio_levels: audio} = project.analysis;
  const selection = project.selection;
  const stale = project.stale.length > 0;
  root.innerHTML = `
    <section id="references" class="panel result-section">
      <div class="section-heading"><div><h2>Informações técnicas</h2><p>Propriedades do arquivo e da faixa decodificada.</p></div></div>
      <dl class="metrics">
        ${metric("Duração", meta.duration + " s")}${metric("FPS médio", (meta.fps === "0/0" ? "Indisponível" : meta.fps) + " · " + meta.timing)}
        ${metric("Quadros reais", meta.frame_count)}${metric("Último timestamp", meta.last_frame + " s")}
        ${metric("Resolução visual", meta.width + " × " + meta.height)}${metric("Proporção", meta.aspect)}
        ${metric("Formato", meta.format.split(",").slice(0, 3).join(", "))}${metric("Codec", meta.codec)}
        ${metric("Rotação da faixa", (meta.rotation ?? 0) + "°")}${metric("Formato de pixels", meta.pixel_format || "Não informado")}
        ${metric("Arquivo", size(meta.size))}${metric("Cor", Object.values(meta.color).join(" · ") || "Não informada")}
        ${metric("Áudio", meta.audio ? meta.audio.codec_name + " · " + meta.audio.channels + " canais" : "Ausente")}
        ${meta.audio?.sample_rate ? metric("Amostragem do áudio", meta.audio.sample_rate + " Hz") : ""}
        ${metric("Tomadas estimadas", (cuts.length + 1) + " · heurística")}
      </dl>
      <details id="diagnostics"><summary>Diagnóstico audiovisual e limites</summary>
        <p>${escape(basis)} ${escape(limits)}</p><p>${escape(meta.duration_basis)}. PTS inicial da faixa: ${escape(meta.stream_start)} s. ${escape(meta.fps_basis || "")}.</p>
        <p>Maior variação consecutiva no quadro ${project.analysis.motion_max}. Luma mínima no quadro ${project.analysis.luma.min}
        e máxima no quadro ${project.analysis.luma.max}.</p>
        ${project.analysis.registration ? `<p>Registro espacial: ${project.analysis.registration.registered} pares
        com correlação suficiente, ${project.analysis.registration.displaced} com deslocamento detectado.</p>` : ""}
        <p>${audio ? escape(audio.error || `Áudio medido · média ${audio.mean_volume ?? "indisponível"} dBFS · pico ${audio.max_volume ?? "indisponível"} dBFS`) : "Sem faixa de áudio."}</p>
      </details>
    </section>
    <section class="panel result-section" aria-labelledby="refs-title">
      <div class="section-heading"><div><h2 id="refs-title">Referências principais</h2><p>Quadros PNG na resolução visual original.</p></div>
      <div class="actions">${button("Linha do tempo", "timeline", "", "secondary")}
      ${button("Recalcular seleção", "reselect")}
      ${button("Refazer medições", "remeasure")}</div></div>
      <div class="reference-grid">${roles.slice(0, 3).map((role) => frameCard(selection[role], role)).join("")}</div>
    </section>
    <section class="panel result-section">
      <div class="section-heading"><div><h2>Grade dos 12 frames principais</h2><p>${selection.grid.length} quadros em ordem cronológica.</p></div>
      <div class="actions">${download("↓ Baixar grade completa", "grid")}${download("↓ Quadros em ZIP", "archive")}</div></div>
      <div class="contact-grid">${selection.grid.map((index, i) => frameCard(index, "", i + 1)).join("")}</div>
    </section>
    ${evidencePanel()}
    ${photometryPanel()}
    <section id="prompts" class="panel result-section">
      <div class="section-heading"><div><h2>Prompts</h2><p>Texto integral em inglês, com histórico individual.</p></div>
      ${stale ? button("Regenerar afetados", "regenerate", "", "primary") : button("Revisar externamente", "external", "", "secondary")}</div>
      ${stale ? '<p class="notice">As referências mudaram. Regenere os prompts afetados antes de copiar.</p>' : ""}
      <div class="prompt-list">${roles.map(promptCard).join("")}</div>
      <details id="order"><summary>Ordem das referências para o gerador de vídeo</summary><ol>
        ${roles.slice(0, 3).map((key) => `<li>${labels[key]} aprovado com o personagem · ${escape(stamp(project.references[selection[key]]))}</li>`).join("")}
        <li>Grade auxiliar de movimento e temporalidade</li></ol>
        <p>As três imagens aprovadas têm prioridade visual. A grade orienta a progressão temporal e deve ficar fora do resultado.</p></details>
    </section>
    <section id="corrections" class="panel result-section">
      <div class="section-heading"><div><h2>Melhorias e Correções</h2><p>Registre critérios locais ou importe uma revisão visual feita externamente.</p></div></div>
      <div class="review-log">${project.history.map(historyItem).join("")}</div>
      <div id="proposal-list">${project.proposals.map(proposalCard).join("")}</div>
      <label for="review-target">O que deseja corrigir?</label>
      <select id="review-target" multiple aria-describedby="target-hint">${roleButtons([...roles, "selection", "grid", "skill"])}</select>
      <p class="muted" id="target-hint">Com a seleção vazia, o Studio tenta identificar os alvos no texto.</p>
      <label for="review-message">Descreva o problema</label><textarea id="review-message" rows="3" maxlength="16000"></textarea>
      <label for="review-attachment">Resultado de comparação (opcional)</label>
      <input id="review-attachment" type="file" accept="image/png,image/jpeg,image/webp,video/*,.mkv,.avi">
      <details id="proposal-detail"><summary>Propor uma regra reutilizável</summary>
      <label for="proposal-text">Regra para aprovação</label><textarea id="proposal-text" maxlength="4000"></textarea></details>
      <div class="actions result-section">${button("Registrar correção", "correct", "", "primary")}
      ${button("Revisar externamente", "external", "", "secondary")}</div>
    </section>`;
  for (const [id, value] of Object.entries(previous)) $("#" + id).value = value;
  for (const id of open) if ($("#" + id)) $("#" + id).open = true;
  for (const option of $("#review-target").options) option.selected = oldTargets.includes(option.value);
}

const eventKinds = {
  pose: "Pose", movement: "Movimento", camera: "Câmera", environment: "Ambiente",
  lighting: "Iluminação", visibility: "Visibilidade", stability: "Estabilidade", other: "Outro",
};

function eventEditor(id) {
  const record = (project.evidence?.events || []).find((item) => item.id === id);
  const at = record?.start_frame ?? project.selection.peak;
  const last = project.analysis.meta.frame_count - 1;
  const fields = {before: "Estado anterior", after: "Estado posterior", direction: "Direção aparente",
    intensity: "Intensidade", physics: "Comportamento físico", relations: "Relações"};
  modal("event", record ? "Corrigir evento" : "Registrar evento", `<div class="event-form">
    <div><label for="event-kind">Categoria</label><select id="event-kind">
      ${Object.entries(eventKinds).map(([key, label]) => `<option value="${key}">${label}</option>`).join("")}
    </select></div>
    <div><label for="event-element">Elemento</label><input id="event-element" maxlength="2400" value="${escape(record?.element)}"></div>
    <div><label for="event-start">Frame inicial</label><input type="number" id="event-start" min="0" max="${last}" value="${at}"></div>
    <div><label for="event-end">Frame final</label><input type="number" id="event-end" min="0" max="${last}" value="${record?.end_frame ?? at}"></div></div>
    <label for="event-description">Descrição observada</label><textarea id="event-description" rows="4" maxlength="2400">${escape(record?.description)}</textarea>
    <label for="event-support">Frames de evidência separados por vírgula</label>
    <input id="event-support" value="${record?.evidence_frames.join(", ") ?? at}">
    <label for="event-confidence">Confiança da observação</label><select id="event-confidence">
      <option value="uncertain">Incerta</option><option value="medium">Média</option><option value="high">Alta</option></select>
    <label><input type="checkbox" id="event-review" ${record?.needs_review !== false ? "checked" : ""}> Requer revisão</label>
    <details><summary>Estados, direção e relações</summary>
    ${Object.entries(fields).map(([key, label]) => `<label for="event-${key}">${label}</label>
      <input id="event-${key}" data-event-field="${key}" maxlength="2400" value="${escape(record?.[key])}">`).join("")}</details>
    <div class="actions">${button("Salvar evento", "save-event", record ? `data-id="${escape(record.id)}"` : "", "primary")}</div>`);
  $("#event-kind").value = record?.kind || "movement";
  $("#event-confidence").value = record?.confidence || "uncertain";
}

function evidencePanel() {
  const data = project.evidence || {};
  const signals = project.analysis.signals || [];
  const candidates = project.analysis.candidates || [];
  const modelState = data.source === "external" ? "Revisão semântica externa importada" :
    data.source === "user" ? "Observações semânticas registradas pelo usuário" : "Análise semântica pendente";
  const timeline = [...(data.events || []), ...(data.continuity || [])]
    .sort((a, b) => a.start_frame - b.start_frame);
  return `<section class="panel result-section" id="evidence">
    <div class="section-heading"><div><h2>Linha do tempo e evidências</h2>
    <p>Análise técnica local concluída · ${modelState}</p></div>
    <div class="actions">${button("Amostra por intervalo", "sample", "", "secondary")}
    ${button("Registrar evento", "edit-event")}
    ${button("Editar observações", "edit-evidence")}</div></div>
    ${data.peak_recommendation ? `<article class="notice"><h3>Intermediário sugerido na revisão · #${data.peak_recommendation.frame}</h3>
      <p>${escape(data.peak_recommendation.time)} s · ${escape(data.peak_recommendation.reason)}</p>
      <div class="actions">${button("Inspecionar sugestão", "evidence-frame", `data-index="${data.peak_recommendation.frame}"`)}
      ${button("Confirmar sugestão", "confirm-frame", `data-role="peak" data-index="${data.peak_recommendation.frame}"`)}</div></article>` : ""}
    <details id="mid-candidates"><summary>Candidatos intermediários · ${candidates.length}</summary>
      ${candidates.map((item) => `<article class="rule-row"><strong>#${item.index} · ${escape(item.time)} s</strong>
      <p>${escape(item.basis)}</p>${button("Inspecionar", "evidence-frame", `data-index="${item.index}"`)}
      ${button("Usar como intermediário", "confirm-frame", `data-role="peak" data-index="${item.index}"`)}</article>`).join("") || "<p>Use Recalcular seleção para obter candidatos de um projeto antigo.</p>"}</details>
    <details id="signal-list"><summary>Sinais computacionais · ${signals.length}</summary>
      ${signals.map((item) => `<article class="rule-row"><strong>${escape(item.kind)} · #${item.frame} · ${escape(item.time)} s</strong>
      <p>${escape(item.description)}</p>${button("Inspecionar", "evidence-frame", `data-index="${item.frame}"`)}</article>`).join("") || "<p>Sem candidatos computacionais armazenados.</p>"}</details>
    <details id="semantic-list" ${timeline.length ? "open" : ""}><summary>Eventos e continuidade revisados · ${timeline.length}</summary>
      ${timeline.map((item) => `<article class="rule-row"><strong>${escape(item.element)} · ${escape(eventKinds[item.kind] || item.visibility)}</strong>
      <p>${escape(item.start_time)}–${escape(item.end_time)} s · #${item.start_frame}–#${item.end_frame} · ${item.needs_review ? "Revisão pendente" : "Observação revisada"} · confiança ${escape(item.confidence)}</p>
      <p>${escape(item.description)}</p><p class="muted">Evidências · ${item.evidence_frames.join(", ")}</p>
      <div class="actions">${button("Inspecionar início", "evidence-frame", `data-index="${item.start_frame}"`)}
      ${item.kind ? button("Corrigir evento", "edit-event", `data-id="${escape(item.id)}"`) :
      button("Corrigir observações", "edit-evidence")}</div></article>`).join("") || "<p>Use a revisão externa ou registre observações verificadas nas imagens.</p>"}</details>
    ${(data.sample_requests || []).map((item) => `<article class="rule-row"><strong>Amostra solicitada · ${escape(item.start_time)}–${escape(item.end_time)} s</strong><p>${escape(item.reason)}</p>
      ${download("Baixar intervalo", "dense-sample?start=" + encodeURIComponent(item.start_time) + "&end=" + encodeURIComponent(item.end_time) + "&count=18", "&")}</article>`).join("")}
  </section>`;
}

function promptCard(role) {
  const version = active(role);
  if (!version) return "";
  const stale = project.stale.includes(role);
  const state = stale ? "Precisa regenerar" : version.approved ? "Aprovado pelo usuário" :
    version.source === "imported" || version.source === "edited" ? "Prompt revisado" :
    version.audit?.evidence_ids.length ? "Com observações semânticas" : "Prompt preliminar";
  const frame = project.references[project.selection[role]];
  const context = role === "video" ?
    `<img class="prompt-grid" loading="lazy" src="${asset("grid")}" alt="Grade cronológica">
      <p class="muted">Eventos usados nesta versão</p>
      ${version.audit?.event_summary?.length ? `<ul class="prompt-events">${version.audit.event_summary.map((line) => `<li>${escape(line)}</li>`).join("")}</ul>`
      : '<p class="muted">Sem eventos revisados vinculados a esta versão.</p>'}` :
    `<div class="prompt-assets"><figure><img loading="lazy" src="${asset("thumb/" + frame.index)}" alt="${escape(labels[role])}">
      <figcaption>${escape(stamp(frame))}</figcaption></figure>
      ${project.character ? `<figure>${attachmentImage(project.character, "character")}<figcaption>Referência do personagem</figcaption></figure>` : ""}</div>`;
  return `<details id="prompt-${role}"><summary>${title[role]} · v${version.number} · ${state}</summary>
    ${context}
    <p class="muted">${escape(localDate(version.date))} · ${escape(version.reason)} · ${version.body.trim().split(/\s+/).length} palavras</p>
    ${version.photometry_protocol ? '<p class="muted">Estrutura do prompt verificada. A aprovação fotográfica requer comparar as imagens geradas externamente.</p>' : ""}
    ${version.audit ? `<p class="muted">Skill · seções ${version.audit.skill_sections.join(", ")} · ${version.audit.evidence_ids.length} evidências revisadas.</p>` : ""}
    <p>${role === "video" ? "Anexe as três imagens aprovadas e a grade na ordem indicada abaixo." :
      "Imagem 01 · quadro extraído. Imagem 02 · referência oficial do personagem."}</p>
    ${role === "video" && project.character ? `<p>Imagem 05 · ${escape(project.character.name)} · identidade oficial.</p>` : ""}
    ${continuityImages().map((item, i) => {
      const start = role === "video" ? (project.character ? 6 : 5) : 3;
      return `<p>Imagem ${String(i + start).padStart(2, "0")} · ${escape(item.name)}
        · continuidade complementar. ${download("Baixar imagem", item.path)}</p>`;
    }).join("")}
    <div class="actions">${button("Copiar prompt", "copy-prompt", `data-role="${role}"${stale ? " disabled" : ""}`)}
      ${button("Histórico e versões", "versions", `data-role="${role}"`)}
      ${button("Editar prompt", "edit-prompt", `data-role="${role}"`)}
      ${button("Solicitar correção", "target", `data-role="${role}"`)}</div>
    <pre>${escape(version.body)}</pre></details>`;
}

function historyItem(entry) {
  const attachments = entry.attachments.map((id) => project.comparisons.find((item) => item.id === id)).filter(Boolean);
  const role = entry.targets.find((target) => roles.slice(0, 3).includes(target)) || "initial";
  const frame = project.selection[role];
  const comparison = attachments.map((item) => {
    const path = "comparison/" + item.id;
    const media = item.kind === "video" ?
      `<video controls preload="metadata" src="${asset(path)}" aria-label="${escape(item.name)}"></video>` :
      attachmentImage(item, path);
    return `<figure>${media}<figcaption>${escape(item.name)} ${continuityButton(item)}</figcaption></figure>`;
  }).join("");
  return `<article class="message"><small class="muted">${escape(localDate(entry.date))}</small>
    <h3>Solicitação</h3><p>${escape(entry.message)}</p><h3>Diagnóstico</h3><p>${escape(entry.diagnostic)}</p>
    ${attachments.length ? `<div class="compare-assets"><figure><img loading="lazy" src="${asset("thumb/" + frame)}"
      alt="Quadro para comparação"><figcaption>${escape(labels[role])}</figcaption></figure>
      ${project.character ? `<figure>${attachmentImage(project.character, "character")}<figcaption>Identidade de referência</figcaption></figure>` : ""}
      ${comparison}</div>` : ""}
    <div class="actions">${attachments.map((item) =>
      download("Baixar comparação · " + escape(item.name), "comparison/" + item.id)).join("")}</div></article>`;
}

function proposalCard(item) {
  return `<article class="rule-row"><h3>${escape(item.text)}</h3>
    <p class="muted">${escape(item.category)} · ${escape(item.problem)}</p>
    <dl><dt>Justificativa</dt><dd>${escape(item.reason)}</dd><dt>Escopo</dt><dd>${escape(item.scope)}</dd>
    <dt>Benefício</dt><dd>${escape(item.benefit)}</dd><dt>Possível consequência</dt><dd>${escape(item.tradeoff)}</dd></dl>
    <div class="actions">${item.status === "pending" ?
      [["Aplicar somente neste projeto", "project"], ["Incorporar à skill", "skill"], ["Descartar sugestão", "dismissed"]]
        .filter(([, decision]) => decision !== "skill" || item.category !== "projeto")
        .map(([name, decision]) => button(name, "proposal", `data-id="${item.id}" data-decision="${decision}"`)).join("") :
      `<p>${{project: "Aplicada ao projeto", skill: "Incorporada à skill", dismissed: "Descartada"}[item.status]}</p>`}</div></article>`;
}

function modal(name, heading, content) {
  dialogName = name;
  $("#modal-title").textContent = heading;
  $("#modal-body").innerHTML = content;
  if (!$("#modal").open) $("#modal").showModal();
}

function frameModal(index) {
  frameView = [...new Set([...project.selection.grid, ...roles.slice(0, 3).map((role) => project.selection[role]), index])].sort((a, b) => a - b);
  framePosition = frameView.indexOf(index);
  showFrame();
}

function showFrame() {
  const index = frameView[framePosition];
  const frame = project.references[index] || timelineFrame;
  modal("frame", stamp(frame), `<div class="frame-view"><img src="${asset("frame/" + index)}" alt="Quadro ${index} em resolução original"></div>
    <div class="actions">${button("← Anterior", "previous", framePosition ? "" : "disabled")}
    ${button("Próximo →", "next", framePosition + 1 < frameView.length ? "" : "disabled")}
    ${button("Alternar zoom", "zoom")}${download("↓ Baixar PNG", "frame/" + index)}</div>`);
}

function timeline(index = project.selection.peak, target = "initial") {
  const total = project.analysis.meta.frame_count;
  timelineFrame = null;
  modal("timeline", "Linha do tempo de quadros", `<div class="timeline">
    <div><label for="timeline-index">Índice · 0 a ${total - 1}</label>
      <input type="number" min="0" max="${total - 1}" step="1" value="${index}" id="timeline-index">
      <input type="range" min="0" max="${total - 1}" step="1" value="${index}" id="timeline-slider" aria-label="Navegar pelos índices dos quadros">
      ${button("Inspecionar quadro", "inspect", "", "secondary")}
      <label for="frame-target">Usar em</label><select id="frame-target">
      ${roleButtons(roles.slice(0, 3))}
      ${project.selection.grid.map((slot, i) => `<option value="grid:${i}">Grade ${i + 1} · #${slot}</option>`).join("")}
      </select>
      <div class="actions result-section">${button("Aplicar quadro", "select-frame", "", "primary")}</div>
    </div><div id="timeline-preview"></div></div>`);
  $("#frame-target").value = target;
  return inspect(index);
}

async function inspect(index) {
  const item = await request(base() + "/frame", "POST", {index});
  timelineFrame = item;
  const preview = $("#timeline-preview");
  if (preview) preview.innerHTML = `<div class="frame-view"><img alt="Quadro ${index}" src="${asset("frame/" + index)}"></div>
    <p class="muted">${escape(stamp(item))} · Luma ${item.luma}/255 · Mudança ${item.motion}/255</p>
    ${download("↓ PNG", "frame/" + index)}`;
}

function versions(role) {
  const entry = project.prompts[role];
  modal("versions", "Versões · " + title[role], entry.versions.slice().reverse().map((version) =>
    `<details ${version.number === entry.active ? "open" : ""}><summary>v${version.number}
      ${version.number === entry.active ? " · ativa" : ""}${version.approved ? " · aprovada" : ""} · ${escape(localDate(version.date))}</summary>
      <p>${escape(version.reason)} ${escape(version.diagnostic)}</p>
      ${version.request ? `<p>${escape(version.request)}</p>` : ""}
      <div class="actions">${button("Copiar versão", "copy-version", `data-role="${role}" data-number="${version.number}"`)}
      ${button(version.approved ? "Remover aprovação" : "Aprovar", "version-decision", `data-role="${role}" data-number="${version.number}" data-decision="approve"`)}
      ${version.number !== entry.active ? button("Restaurar", "version-decision", `data-role="${role}" data-number="${version.number}" data-decision="restore"`) : ""}
      ${version.number > 1 ? button("Comparar com anterior", "compare", `data-role="${role}" data-number="${version.number}"`) : ""}</div>
      <pre>${escape(version.body)}</pre></details>`).join(""));
}

function compareBody(oldText, newText) {
  const left = oldText.split("\n"), right = newText.split("\n");
  function show(lines, other) {
    const matching = new Set(other);
    return lines.map((line) => matching.has(line) || !line ? escape(line) : `<mark>${escape(line)}</mark>`).join("\n");
  }
  return `<div class="diff"><div><h3>Anterior</h3><pre>${show(left, right)}</pre></div>
    <div><h3>Selecionada</h3><pre>${show(right, left)}</pre></div></div>`;
}

async function history() {
  const items = await request("/api/projects");
  modal("history", "Histórico de projetos", `<div class="project-list">${items.length ? items.map((item) =>
    `<article class="project-row"><div><strong>${escape(item.name)}</strong><p class="muted">${escape(item.source?.name || "Sem vídeo")} · ${escape(localDate(item.updated))}</p></div>
    <div class="actions">${button("Abrir", "open-project", `data-id="${item.id}"`, "secondary")}
    ${button("Renomear", "rename", `data-id="${item.id}"`)}
    ${button("Duplicar", "duplicate", `data-id="${item.id}"`)}
    ${button("Excluir", "delete", `data-id="${item.id}"`, "ghost danger")}</div></article>`).join("") : "<p>Nenhum projeto criado.</p>"}</div>
    <div class="actions">${button("Novo projeto", "new", "", "primary")}</div>`);
}

async function skillEditor() {
  const skill = await request("/api/skill");
  const ruleText = (entry) => entry.rules.map((rule) => `[${rule.enabled ? "ativa" : "desativada"}] ${rule.category} · ${rule.text}`).join("\n");
  modal("skill", "Video Reconstruction Master", `<p>Versão ${skill.active.version} · ${escape(localDate(skill.active.date))}</p>
    <details id="skill-original"><summary>Skill original · SHA-256 ${escape(skill.hash.slice(0, 12))}</summary>
      ${button("Copiar skill original", "copy-dom", 'data-element="original-body"')}
      <pre id="original-body">${escape(skill.original)}</pre></details>
    <details id="skill-rules" open><summary>Regras permanentes</summary>
      ${skill.active.rules.map((rule) => rule.mandatory ?
        `<article class="rule-row"><strong>Protocolo permanente</strong><pre>${escape(rule.text)}</pre></article>` : `<div class="rule-row"><p>${escape(rule.category)} · ${rule.enabled ? "Ativa" : "Desativada"}</p>
      <label for="rule-${rule.id}">Texto da regra</label>
      <textarea id="rule-${rule.id}" maxlength="4000">${escape(rule.text)}</textarea>
      <div class="actions">${button("Salvar edição", "edit-rule", `data-id="${rule.id}"`)}
      ${button(rule.enabled ? "Desativar" : "Ativar", "toggle-rule", `data-id="${rule.id}" data-enable="${!rule.enabled}"`)}</div></div>`).join("") || "<p>Sem regras adicionais aprovadas.</p>"}
      <label for="new-rule">Nova regra</label><textarea id="new-rule" maxlength="4000"></textarea>
      <label for="rule-category">Escopo</label><select id="rule-category"><option value="preferência">Preferência permanente</option><option value="geral">Aprendizado geral</option></select>
      ${button("Adicionar regra", "add-rule", "", "secondary")}</details>
    <details><summary>Histórico da skill</summary>${skill.versions.slice().reverse().map((entry) =>
      `<article class="rule-row"><h3>Versão ${entry.version}</h3><p>${escape(entry.reason)} · ${escape(localDate(entry.date))}</p>
      ${entry.version !== skill.active.version ? `<div class="actions">
        ${button("Comparar com atual", "compare-skill", `data-version="${entry.version}"`)}
        ${button("Restaurar", "restore-skill", `data-version="${entry.version}"`)}</div>` : ""}</article>`).join("")}</details>
    <details><summary>Importar ou copiar configuração de regras</summary>
      <label for="skill-config">JSON das regras</label><textarea id="skill-config" rows="5">${escape(JSON.stringify({rules: skill.active.rules}, null, 2))}</textarea>
      <div class="actions">${button("Copiar configuração", "copy-dom", 'data-element="skill-config"')}
      ${button("Importar regras", "import-skill")}</div></details>
    ${project?.proposals.some((entry) => entry.status === "pending") ?
      `<details><summary>Sugestões pendentes do projeto aberto</summary>${project.proposals.filter((entry) => entry.status === "pending").map(proposalCard).join("")}</details>` : ""}
    <div id="skill-compare" tabindex="-1"></div>`);
  $("#skill-compare").compare = (number) => {
    const container = $("#skill-compare");
    const before = skill.versions.find((version) => version.version === number);
    container.innerHTML = compareBody(ruleText(before), ruleText(skill.active));
    container.focus();
    container.scrollIntoView({block: "nearest"});
  };
}

function settings() {
  modal("settings", "Configurações", `<div class="rule-row">
    <h3>Controle da instalação</h3><p>Proprietário do projeto no GitHub: <strong>gustavohbarreto</strong>.</p>
    <p>Quem controla os arquivos e o diretório de dados do usuário do sistema operacional administra esta instalação local.</p>
    <p>FFmpeg e FFprobe: ${runtime?.ffmpeg ? "disponíveis" : "indisponíveis"}.</p>
    <div class="actions result-section">${button("Sair do Studio", "logout")}${button("Revogar sessões locais", "revoke", "", "ghost danger")}</div></div>
    <div class="rule-row"><h3>ChatGPT</h3><p id="connection-detail">${escape(runtime?.chatgpt?.message || "Autenticação direta indisponível.")}</p>
    <p>Para revisar externamente, abra um projeto analisado, copie o pacote e anexe apenas os arquivos que deseja compartilhar. Você escolhe a conta no ChatGPT.</p>
    <div class="actions">${button("Conectar ChatGPT", "connect", 'disabled aria-describedby="connection-detail"')}
      ${project?.analysis ? button("Preparar revisão externa", "external") : ""}</div></div>`);
}

function external() {
  try { reviewContext = JSON.parse(browserStorage("getItem", "studio:review:" + project.id)); }
  catch { reviewContext = null; }
  modal("external", "Revisão visual externa", `<p>Selecione os prompts que podem mudar. Copie o pacote para uma conversa na conta ChatGPT que escolher.
    Anexe a grade ou descompacte os lotes e envie as imagens em ordem. Inclua os três quadros principais, a referência
    do personagem e o material de comparação que desejar compartilhar. Se fizer vários envios, confirme no ChatGPT
    quando concluir os anexos.</p>
    <div class="actions result-section">${download("Baixar lotes de revisão", "visual-batches")}
    ${download("Baixar grade", "grid")}
    ${roles.slice(0, 3).map((role) => download(labels[role], "frame/" + project.selection[role])).join("")}
    ${project.character ? download("Referência do personagem", "character") : ""}
    ${(project.extra_references || []).map((item, index) => download("Referência " + (index + 1), "reference/" + item.id)).join("")}
    ${continuityImages().map((item, i) => download("Continuidade aprovada " + (i + 1), item.path)).join("")}</div>
    <label for="external-target">Prompts autorizados</label>
    <select id="external-target" multiple>${roleButtons(currentRoles())}</select>
    <p class="muted">Seleção vazia inclui os quatro prompts. Verifique o texto e os arquivos antes de compartilhar.</p>
    <div class="actions result-section">${button("Copiar pacote de revisão", "copy-packet", "", "secondary")}</div>
    <label for="external-response">JSON retornado pela revisão</label>
    <textarea id="external-response" rows="7" spellcheck="false"></textarea>
    <div class="actions result-section">${button("Importar revisão", "import-review", "", "primary")}</div>`);
}

async function clipboard(value) {
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(value);
      notify("Texto completo copiado.");
      return;
    } catch {
      // Clipboard permission can be disabled in browser settings.
    }
  }
  const field = document.createElement("textarea");
  field.value = value;
  const root = $("#modal").open ? $("#modal-body") : document.body;
  root.append(field);
  field.select();
  if (document.execCommand("copy")) {
    field.remove();
    notify("Texto completo copiado.");
  } else {
    notify("Use Ctrl+C ou ⌘C para copiar o texto selecionado.");
  }
}

async function newProject(name = "") {
  reviewContext = null;
  const created = await request("/api/projects", "POST", {name});
  display(created);
  return created;
}

async function upload(file, kind, projectId) {
  if (!file) return;
  if (uploading) throw new Error("Aguarde o envio em andamento.");
  uploading = true;
  renderProgress();
  try {
    const item = projectId ? {id: projectId} : project && !(kind === "video" && project.analysis) ?
      project : await newProject(kind === "video" ? file.name.slice(0, 120) : "");
    const response = await fetch(base(item) + "/upload/" + kind, {
      method: "POST", headers: {"X-Studio-Request": "1", "X-Filename": encodeURIComponent(file.name)},
      body: file,
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Falha no envio do arquivo.");
    if (kind !== "comparison" && project?.id === item.id) display(data);
    notify("Arquivo recebido.");
    return data;
  } finally {
    uploading = false;
    renderProgress();
  }
}

async function mutate(path, body, method = "POST") {
  const id = project.id;
  const item = await request(base() + path, method, body);
  if (project?.id === id) display(item);
  return item;
}

const selected = (selector) => [...$(selector).selectedOptions].map((option) => option.value);
const closeDialog = () => $("#modal").close();
const actionHandlers = {
  "pick-video": () => $("#source-input").click(),
  "pick-character": () => $("#character-input").click(),
  "pick-references": () => $("#reference-input").click(),
  "remove-reference": ({id}) => mutate("/upload/reference/" + id, undefined, "DELETE"),
  async "save-intent"() {
    await mutate("/intent", {intent: $("#desired-changes").value}, "PATCH");
    notify("Alterações desejadas salvas.");
  },
  "remove-video": () => mutate("/upload/video", undefined, "DELETE"),
  "remove-character": () => mutate("/upload/character", undefined, "DELETE"),
  async new() {
    modal("new", "Novo projeto", `<label for="project-name">Nome do projeto</label>
      <input id="project-name" maxlength="120" autocomplete="off">
      <div class="actions result-section">${button("Criar projeto", "create", "", "primary")}</div>`);
  },
  async create() { await newProject($("#project-name").value); closeDialog(); },
  async analyze() {
    const id = project.id;
    const value = $("#desired-changes").value.trim();
    if (value !== (project.intent || "")) await mutate("/intent", {intent: value}, "PATCH");
    if (project?.id === id) await mutate("/analyze");
  },
  cancel: () => mutate("/cancel"),
  history,
  skill: skillEditor,
  settings,
  pair: () => pair($("#access-code").value),
  revoke() {
    const message = runtime?.workspace === "local"
      ? "O Studio encerrará as sessões da instalação pessoal e criará um novo código de acesso."
      : "O Studio encerrará todas as sessões deste espaço de trabalho.";
    modal("revoke", "Revogar sessões locais", `<p>${message}</p>
      <div class="actions result-section">${button("Cancelar", "settings")}${button("Confirmar revogação", "revoke-all", "", "ghost danger")}</div>`);
  },
  async logout() {
    await request("/api/session/logout", "POST");
    showAccess(false);
  },
  async "revoke-all"() {
    await request("/api/session/revoke", "POST");
    showAccess(false);
    notify("As sessões deste espaço de trabalho foram revogadas.");
  },
  close: closeDialog,
  async "open-project"({id}) { display(await request("/api/projects/" + id)); closeDialog(); },
  async rename({id}) {
    const item = await request("/api/projects/" + id);
    modal("rename", "Renomear projeto", `<label for="rename-value">Nome</label><input id="rename-value" maxlength="120" value="${escape(item.name)}">
      <div class="actions result-section">${button("Salvar nome", "save-name", `data-id="${id}"`, "primary")}</div>`);
  },
  async "save-name"({id}) {
    const item = await request("/api/projects/" + id, "PATCH", {name: $("#rename-value").value});
    if (project?.id === id) display(item);
    await history();
  },
  async duplicate({id}) {
    display(await request("/api/projects/" + id + "/duplicate", "POST", {}));
    closeDialog();
    notify("Projeto duplicado.");
  },
  delete({id}) {
    modal("delete", "Excluir projeto", `<p>Essa ação remove o vídeo, os quadros e o histórico da cópia local deste projeto.</p>
      <div class="actions result-section">${button("Cancelar", "history")}${button("Confirmar exclusão", "confirm-delete", `data-id="${id}"`, "ghost danger")}</div>`);
  },
  async "confirm-delete"({id}) {
    await request("/api/projects/" + id, "DELETE");
    if (project?.id === id) display(null);
    await history();
  },
  view: ({index}) => frameModal(Number(index)),
  previous() { framePosition--; showFrame(); },
  next() { framePosition++; showFrame(); },
  zoom() { $(".frame-view", $("#modal-body")).classList.toggle("zoomed"); },
  timeline: () => timeline(),
  "evidence-frame": ({index}) => timeline(Number(index), "peak"),
  "replace-frame": ({role, index}) => timeline(Number(index), role),
  async "confirm-frame"({role, index}) {
    await mutate("/selection", {role, index: Number(index)});
    notify("Referência confirmada.");
  },
  async "continuity-reference"({id, approve}) {
    await mutate("/continuity-reference", {id, approved: approve === "true"});
    notify(approve === "true" ? "Referência aprovada para continuidade." : "Referência retirada da continuidade.");
  },
  "edit-photo-shared"() {
    const current = {...project.photometry?.shared};
    if ((project.photometry?.character_id ?? null) !== (project.character?.id ?? null)) {
      for (const field of ["identity", "pigmentation", "materials"]) delete current[field];
    }
    modal("photo", "Contexto fotográfico compartilhado", `<p class="muted">Registre somente o que verificou nas referências. Use inglês para levar as observações diretamente aos prompts.</p>
      <label for="photo-shared-status">Estado das observações</label>
      <select id="photo-shared-status">${photoOptions(photoStates, current.status || "pending")}</select>
      ${Object.entries(sharedFields).map(([key, label]) => `<label for="photo-s-${key}">${label}</label>
        <textarea id="photo-s-${key}" data-shared-photo="${key}" rows="2" maxlength="2400">${escape(current[key])}</textarea>`).join("")}
      <div class="actions">${button("Salvar contexto", "save-photo-shared", "", "primary")}</div>`);
  },
  async "save-photo-shared"() {
    const shared = {status: $("#photo-shared-status").value};
    for (const field of $$("[data-shared-photo]", $("#modal-body"))) shared[field.dataset.sharedPhoto] = field.value;
    await mutate("/photometry", {shared});
    closeDialog();
  },
  "edit-photo-region": ({frame, region}) => photoRegionEditor(frame === undefined ? project.selection.peak : Number(frame), region || "face"),
  async "save-photo-region"({frame, region}) {
    const row = {frame: Number($("#photo-frame").value), region: $("#photo-region").value,
      status: $("#photo-status").value, note: $("#photo-note").value};
    const bounds = [0, 1, 2, 3].map((i) => $("#photo-c" + i).value);
    if (bounds.some(Boolean)) {
      if (!bounds.every(Boolean)) throw new Error("Preencha as quatro coordenadas ou deixe todas em branco.");
      row.bounds = bounds.map(Number);
    }
    const existing = (project.photometry?.regions || []).filter((item) =>
      !(item.frame === Number(frame) && item.region === region) && !(item.frame === row.frame && item.region === row.region));
    await mutate("/photometry", {regions: [...existing, row]});
    closeDialog();
  },
  async "remove-photo-region"({frame, region}) {
    await mutate("/photometry", {regions: project.photometry.regions.filter((item) =>
      item.frame !== Number(frame) || item.region !== region)});
    closeDialog();
  },
  remeasure: () => mutate("/remeasure"),
  async reselect() {
    await mutate("/reselect", {});
    notify("Seleção atualizada com as medições disponíveis.");
  },
  attachment({path}) {
    const id = path.split("/")[1];
    const item = id ? project.extra_references.find((image) => image.id === id) : project.character;
    modal("attachment", item.name, `<div class="frame-view">${attachmentImage(item, path, "attachment-full")}</div>
      <div class="actions">${button("Zoom", "zoom")}${download("Baixar referência", path)}</div>`);
  },
  sample() {
    modal("sample", "Amostra de intervalo", `<p class="muted">Escolha um intervalo para baixar até 24 quadros reais com timestamps medidos.</p>
      <label for="sample-start">Início em segundos</label><input id="sample-start" type="number" min="0" step="any" value="0">
      <label for="sample-end">Fim em segundos</label><input id="sample-end" type="number" min="0" step="any" max="${project.analysis.meta.last_frame}" value="${project.analysis.meta.last_frame}">
      <label for="sample-count">Quantidade máxima</label><input id="sample-count" type="number" min="2" max="24" value="12">
      <div class="actions">${button("Baixar amostra", "download-sample", "", "primary")}</div>`);
  },
  async "download-sample"() {
    const params = new URLSearchParams({start: $("#sample-start").value,
      end: $("#sample-end").value, count: $("#sample-count").value});
    notify("Preparando amostra…");
    const response = await fetch(asset("dense-sample") + "?" + params);
    if (!response.ok) throw new Error((await response.json()).error);
    const file = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = file;
    link.download = "amostra-de-intervalo.zip";
    link.click();
    setTimeout(() => URL.revokeObjectURL(file), 5000);
    notify("Amostra preparada.");
  },
  "edit-event": ({id}) => eventEditor(id),
  async "save-event"({id}) {
    const row = {kind: $("#event-kind").value, element: $("#event-element").value,
      description: $("#event-description").value, confidence: $("#event-confidence").value,
      needs_review: $("#event-review").checked, start_frame: Number($("#event-start").value),
      end_frame: Number($("#event-end").value),
      evidence_frames: $("#event-support").value.split(",").filter(value => value.trim()).map(Number)};
    for (const input of $$("[data-event-field]", $("#modal-body"))) row[input.dataset.eventField] = input.value;
    const events = [...(project.evidence?.events || [])];
    if (id) {
      row.id = id;
      const index = events.findIndex((item) => item.id === id);
      if (index < 0) throw new Error("Este evento pertence a outra versão das observações.");
      events[index] = row;
    } else {
      events.push(row);
    }
    await mutate("/evidence", {events});
    closeDialog();
    notify("Evento salvo.");
  },
  "edit-evidence"() {
    const fields = ["events", "continuity", "frame_observations", "sample_requests"];
    const value = Object.fromEntries(fields.map((key) => [key, project.evidence?.[key] || []]));
    if (project.evidence?.peak_recommendation) value.peak_recommendation = project.evidence.peak_recommendation;
    modal("evidence", "Editar observações do projeto", `<p class="muted">Use os campos do pacote de revisão.
      Em eventos, informe a categoria (kind), o elemento, descrição, índices inicial e final e quadros de evidência. Os timestamps são recalculados ao salvar.</p>
      <label for="evidence-source">Observações em JSON</label><textarea id="evidence-source" rows="16" spellcheck="false">${escape(JSON.stringify(value, null, 2))}</textarea>
      <div class="actions">${button("Salvar observações", "save-evidence", "", "primary")}</div>`);
  },
  async "save-evidence"() {
    await mutate("/evidence", JSON.parse($("#evidence-source").value));
    closeDialog();
    notify("Observações salvas.");
  },
  "edit-prompt"({role}) {
    modal("edit-prompt", "Editar " + title[role], `<label for="prompt-editor">Texto integral</label>
      <textarea id="prompt-editor" rows="17">${escape(active(role).body)}</textarea>
      <div class="actions">${button("Salvar nova versão", "save-prompt", `data-role="${role}"`, "primary")}</div>`);
  },
  async "save-prompt"({role}) {
    await mutate("/edit-prompt", {role, body: $("#prompt-editor").value});
    closeDialog();
    notify("Nova versão salva.");
  },
  inspect: () => inspect(Number($("#timeline-index").value)),
  async "select-frame"() {
    const [role, slot] = $("#frame-target").value.split(":");
    await mutate("/selection", {index: Number($("#timeline-index").value), role, slot: Number(slot)});
    closeDialog();
    notify("Quadro atualizado.");
  },
  async regenerate() { await mutate("/generate", {roles: project.stale}); notify("Prompts afetados regenerados."); },
  "copy-prompt": ({role}) => clipboard(active(role).body),
  "copy-version": ({role, number}) => clipboard(project.prompts[role].versions.find((v) => v.number === Number(number)).body),
  "copy-dom": ({element}) => clipboard($("#" + element).value ?? $("#" + element).textContent),
  versions: ({role}) => versions(role),
  async "version-decision"({role, number, decision}) {
    await mutate("/prompt/" + role, {version: Number(number), decision});
    versions(role);
  },
  compare({role, number}) {
    const index = Number(number) - 1;
    const list = project.prompts[role].versions;
    modal("compare", `${title[role]} · v${index} e v${index + 1}`,
      button("Voltar às versões", "versions", `data-role="${role}"`) + compareBody(list[index - 1].body, list[index].body));
  },
  target({role}) {
    for (const option of $("#review-target").options) option.selected = option.value === role;
    $("#review-message").focus();
  },
  async correct() {
    const message = $("#review-message").value;
    const attachment = $("#review-attachment").files[0];
    const proposed = $("#proposal-text").value;
    const roles = selected("#review-target");
    if (!message.trim()) throw new Error("Descreva o que precisa ser corrigido.");
    const id = project.id;
    let attachmentId = null;
    if (attachment) {
      const uploaded = await upload(attachment, "comparison", id);
      attachmentId = uploaded.comparisons[uploaded.comparisons.length - 1].id;
    }
    const item = await request(base({id}) + "/correction", "POST", {message, roles, attachment: attachmentId, proposed});
    if (project?.id === id) {
      $("#review-message").value = "";
      $("#proposal-text").value = "";
      for (const option of $("#review-target").options) option.selected = false;
      display(item);
    }
    notify("Correção registrada.");
  },
  async proposal({id, decision}) {
    await mutate("/proposal", {id, decision});
    if (dialogName === "skill" && $("#modal").open) await skillEditor();
    notify("Decisão registrada.");
  },
  async "add-rule"() {
    await request("/api/skill/rule", "POST", {text: $("#new-rule").value, category: $("#rule-category").value});
    await skillEditor();
  },
  async "edit-rule"({id}) {
    await request("/api/skill/rule", "POST", {id, text: $("#rule-" + id).value});
    await skillEditor();
  },
  async "toggle-rule"({id, enable}) {
    await request("/api/skill/rule", "POST", {id, enabled: enable === "true"});
    await skillEditor();
  },
  async "restore-skill"({version}) {
    await request("/api/skill/restore", "POST", {version: Number(version)});
    await skillEditor();
  },
  "compare-skill": ({version}) => $("#skill-compare").compare(Number(version)),
  async "import-skill"() {
    const config = JSON.parse($("#skill-config").value);
    await request("/api/skill/import", "POST", config);
    await skillEditor();
  },
  external,
  async "copy-packet"() {
    const target = selected("#external-target");
    const data = await request(base() + "/review-packet", "POST", {roles: target.length ? target : currentRoles()});
    reviewContext = data.context;
    browserStorage("setItem", "studio:review:" + project.id, JSON.stringify(reviewContext));
    await clipboard(data.packet);
  },
  async "import-review"() {
    if (!reviewContext) throw new Error("Copie o pacote de revisão antes de importar a resposta.");
    const raw = $("#external-response").value.trim().replace(/^```(?:json)?\s*|\s*```$/gi, "");
    const review = JSON.parse(raw);
    await mutate("/import-review", {review, context: reviewContext});
    browserStorage("removeItem", "studio:review:" + project.id);
    closeDialog();
    notify("Revisão externa importada.");
  },
};

document.addEventListener("click", async (event) => {
  const target = event.target.closest("[data-action]");
  if (!target || target.disabled) return;
  const handler = actionHandlers[target.dataset.action];
  if (!handler) return;
  try {
    await handler(target.dataset);
  } catch (error) {
    notify(error.message);
  }
});

document.addEventListener("input", (event) => {
  if (event.target.id === "timeline-slider") $("#timeline-index").value = event.target.value;
  if (event.target.id === "timeline-index") $("#timeline-slider").value = event.target.value;
});
document.addEventListener("dragover", (event) => {
  const target = event.target.closest("#video-drop");
  if (!target || !event.dataTransfer.types.includes("Files")) return;
  event.preventDefault();
  target.classList.add("dragging");
});
document.addEventListener("dragleave", (event) => {
  const target = event.target.closest("#video-drop");
  if (target && !target.contains(event.relatedTarget)) target.classList.remove("dragging");
});
document.addEventListener("drop", (event) => {
  const target = event.target.closest("#video-drop");
  if (!target) return;
  event.preventDefault();
  target.classList.remove("dragging");
  upload(event.dataTransfer.files[0], "video").catch((error) => notify(error.message));
});
for (const [input, kind] of [["#source-input", "video"], ["#character-input", "character"]]) {
  $(input).addEventListener("change", (event) => {
    const file = event.target.files[0];
    event.target.value = "";
    upload(file, kind).catch((error) => notify(error.message));
  });
}

$("#reference-input").addEventListener("change", async (event) => {
  const files = [...event.target.files];
  event.target.value = "";
  try {
    if (!files.length) return;
    const id = project?.id || (await newProject()).id;
    for (const file of files) await upload(file, "reference", id);
  } catch (error) {
    notify(error.message);
  }
});

function showAccess(authorized) {
  for (const node of [$(".topbar"), $("main"), $("footer")]) node.hidden = !authorized;
  $("#pairing").hidden = authorized;
  $("#boot-note").hidden = true;
  if (!authorized) {
    clearTimeout(pollTimer);
    if ($("#modal").open) closeDialog();
    $("#modal-body").textContent = "";
    reviewContext = null;
    timelineFrame = null;
    display(null, true, false);
  }
}

async function pair(code) {
  if (!code.trim()) throw new Error("Informe o código desta instalação.");
  await openSession({code: code.trim()});
}

async function openSession(credential) {
  await request("/api/session", "POST", credential);
  $("#access-code").value = "";
  await initialize();
}

async function initialize() {
  try {
    runtime = await request("/api/status");
    const last = browserStorage("getItem", lastProjectKey());
    display(null);
    if (last) {
      try { display(await request("/api/projects/" + last)); } catch { display(null); }
    }
    $("#engine-status").classList.add(runtime.ffmpeg ? "good" : "bad");
    $("#engine-status").innerHTML = `<span></span> FFmpeg ${runtime.ffmpeg ? "disponível" : "indisponível"}`;
    $("#version").textContent = "v" + runtime.version;
    renderProgress();
    showAccess(true);
  } catch (error) {
    showAccess(false);
    if (runtime !== null || !error.message.includes("Abra uma sessão")) notify(error.message);
  }
}

const launchTicket = new URLSearchParams(location.hash.slice(1)).get("launch");
if (launchTicket) {
  window.history.replaceState(null, "", location.pathname + location.search);
  openSession({ticket: launchTicket}).catch((error) => { showAccess(false); notify(error.message); });
} else {
  initialize();
}
$("#access-code").addEventListener("keydown", (event) => {
  if (event.key === "Enter") pair(event.target.value).catch((error) => notify(error.message));
});
