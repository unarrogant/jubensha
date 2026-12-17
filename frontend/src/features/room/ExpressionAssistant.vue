<script setup>
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { getEnglishExpression } from "../../services/api";

const props = defineProps({ roomId: String, playerId: String, scaffold: Object });
const mode = ref("translate");
const level = ref("natural");
const text = ref("");
const result = ref(null);
const error = ref("");
const busy = ref(false);
let requestVersion = 0;
const validInput = computed(() => mode.value === "translate"
  ? /[\u3400-\u9fff]/.test(text.value)
  : /[A-Za-z]/.test(text.value) && !/[\u3400-\u9fff]/.test(text.value));
const canGenerate = computed(() => Boolean(props.roomId && props.playerId) && validInput.value && !busy.value);
const placeholder = computed(() => mode.value === "translate"
  ? "输入你想表达的中文，例如：我想知道你昨晚在哪里。"
  : "Enter an English sentence, for example: I think the story has changed.");

watch([mode, text, level], () => {
  requestVersion++;
  busy.value = false;
  result.value = null;
  error.value = "";
});
onBeforeUnmount(() => window.speechSynthesis?.cancel());

async function generate() {
  if (!canGenerate.value) return;
  busy.value = true;
  const currentRequest = ++requestVersion;
  error.value = "";
  result.value = null;
  try {
    const response = await getEnglishExpression(props.roomId, props.playerId, {
      mode: mode.value, text: text.value.trim(), level: level.value,
    });
    if (currentRequest === requestVersion) result.value = response;
  } catch (requestError) {
    if (currentRequest === requestVersion) {
      error.value = mode.value === "improve" && requestError.message.startsWith("请求失败")
        ? "The assistant could not process your sentence. Please try again."
        : requestError.message;
    }
  } finally {
    if (currentRequest === requestVersion) busy.value = false;
  }
}

async function copy(value) {
  try {
    await navigator.clipboard.writeText(value);
    error.value = mode.value === "translate" ? "已复制。" : "Copied.";
  } catch {
    error.value = mode.value === "translate"
      ? "当前浏览器无法复制。"
      : "Copy is unavailable in this browser.";
  }
}

function speak(value, rate = 1) {
  if (!("speechSynthesis" in window)) {
    error.value = "Speech playback is unavailable in this browser.";
    return;
  }
  window.speechSynthesis.cancel();
  const utterance = new SpeechSynthesisUtterance(value);
  utterance.lang = "en-US";
  utterance.rate = rate;
  window.speechSynthesis.speak(utterance);
}

function usePattern(pattern) {
  mode.value = "improve";
  text.value = pattern;
  result.value = null;
  error.value = "";
}

const groups = computed(() => props.scaffold?.sentence_patterns || []);
</script>

<template>
  <section class="expression">
    <div class="mode-tabs" role="tablist" aria-label="Expression mode">
      <button type="button" :aria-selected="mode === 'translate'" @click="mode = 'translate'">中文 → English</button>
      <button type="button" :aria-selected="mode === 'improve'" @click="mode = 'improve'">Analyze &amp; Improve</button>
    </div>

    <label class="field-label" for="expression-input">
      {{ mode === "translate" ? "想用英语表达什么？" : "Analyze and improve your English" }}
    </label>
    <textarea
      id="expression-input"
      v-model="text"
      maxlength="500"
      rows="3"
      :lang="mode === 'translate' ? 'zh-CN' : 'en'"
      :placeholder="placeholder"
      @keydown.ctrl.enter="generate"
      @keydown.meta.enter="generate"
    ></textarea>

    <template v-if="mode === 'translate'">
      <p class="mode-help">请输入中文。英文人名可以保留在句子里。</p>
    </template>
    <template v-else>
      <p class="mode-help">English input only. Corrections and explanations are provided in English.</p>
      <label class="field-label" for="expression-level">Style</label>
      <select id="expression-level" v-model="level">
        <option value="beginner">Simple</option>
        <option value="natural">Natural</option>
        <option value="advanced">Advanced</option>
      </select>
    </template>

    <button class="generate" type="button" :disabled="!canGenerate" @click="generate">
      {{ busy ? "Working…" : mode === "translate" ? "Translate into English" : "Analyze & Improve" }}
    </button>
    <p v-if="mode === 'translate' && text && !validInput" class="validation" role="status">请用中文输入。</p>
    <p v-if="mode === 'improve' && text && !validInput" class="validation" role="status">Please enter an English sentence without Chinese characters.</p>
    <p v-if="error" class="validation" role="status">{{ error }}</p>

    <div v-if="result?.mode === 'translate'" class="result-list" aria-live="polite">
      <article v-for="variant in result.variants" :key="variant.level" class="result-card">
        <div class="result-heading">
          <b>{{ { beginner: "简单", natural: "自然", advanced: "进阶" }[variant.level] }}</b>
          <span>{{ variant.text }}</span>
        </div>
        <div class="result-actions">
          <button type="button" @click="speak(variant.text)">🔊 朗读</button>
          <button type="button" @click="speak(variant.text, 0.72)">慢速</button>
          <button type="button" @click="copy(variant.text)">复制</button>
        </div>
      </article>
    </div>

    <article v-if="result?.mode === 'improve'" class="result-card correction" aria-live="polite">
      <span class="result-heading">Analysis &amp; improvement</span>
      <p class="corrected">{{ result.corrected_text }}</p>
      <div class="result-actions">
        <button type="button" @click="speak(result.corrected_text)">🔊 Listen</button>
        <button type="button" @click="speak(result.corrected_text, 0.72)">Slow</button>
        <button type="button" @click="copy(result.corrected_text)">Copy</button>
      </div>
      <p v-if="result.explanation" class="explanation">{{ result.explanation }}</p>
      <ul v-if="result.changes.length" class="changes">
        <li v-for="(change, index) in result.changes" :key="`${change.before}-${index}`">
          <span><del>{{ change.before }}</del> → <strong>{{ change.after }}</strong></span>
          <small>{{ change.reason }}</small>
        </li>
      </ul>
      <p v-if="result.natural_alternative" class="alternative">
        <b>More natural</b><br />{{ result.natural_alternative }}
        <button type="button" @click="copy(result.natural_alternative)">Copy</button>
      </p>
    </article>

    <details v-if="groups.length" class="phrasebook">
      <summary>常用剧本表达</summary>
      <section v-for="group in groups" :key="group.category">
        <h4>{{ group.category }}</h4>
        <button v-for="item in group.items" :key="item.pattern" type="button" @click="usePattern(item.pattern)">
          <b>{{ item.pattern }}</b><span>{{ item.meaning }}</span>
        </button>
      </section>
    </details>
  </section>
</template>

<style scoped>
.expression { display: grid; gap: 10px; }
.mode-tabs, .result-actions { display: flex; flex-wrap: wrap; gap: 7px; }
.mode-tabs button, .result-actions button, .alternative button {
  border: 1px solid var(--line); border-radius: 999px; padding: 6px 10px;
  background: transparent; color: var(--paper); cursor: pointer; font: inherit; font-size: 12px;
}
.mode-tabs button[aria-selected="true"] { background: var(--wash); border-color: var(--acc); }
.field-label { color: var(--paper); font-size: 12px; font-weight: 700; }
textarea, select {
  box-sizing: border-box; width: 100%; border: 1px solid var(--line); border-radius: 9px;
  padding: 10px; background: rgba(0,0,0,.18); color: var(--paper); font: inherit; font-size: 13px;
}
textarea { resize: vertical; }
textarea::placeholder { color: var(--faint); }
.mode-help, .validation, .explanation { margin: 0; color: var(--faint); font-size: 12px; line-height: 1.55; }
.validation { color: var(--warn, #e3a861); }
.generate { border: 0; border-radius: 8px; padding: 10px; color: var(--paper); background: var(--acc); cursor: pointer; font: inherit; font-weight: 700; }
.generate:disabled { opacity: .45; cursor: not-allowed; }
.result-list { display: grid; gap: 8px; }
.result-card { border: 1px solid var(--line); border-radius: 10px; padding: 11px; background: rgba(0,0,0,.12); }
.result-heading { display: grid; gap: 5px; color: var(--paper); font-size: 13px; line-height: 1.55; }
.result-heading b, .result-heading > span:first-child { color: var(--acc); font-size: 11px; text-transform: uppercase; letter-spacing: .05em; }
.result-actions { margin-top: 9px; }
.corrected { margin: 7px 0 0; color: var(--paper); font-size: 15px; line-height: 1.55; }
.explanation { margin-top: 10px; color: var(--paper); }
.changes { display: grid; gap: 8px; margin: 10px 0 0; padding-left: 18px; color: var(--paper); font-size: 12px; }
.changes li { display: grid; gap: 3px; }
.changes del { color: var(--faint); }
.changes small { color: var(--faint); line-height: 1.5; }
.alternative { margin: 12px 0 0; color: var(--paper); font-size: 13px; line-height: 1.6; }
.alternative b { color: var(--acc); font-size: 11px; text-transform: uppercase; }
.phrasebook { border-top: 1px solid var(--line); padding-top: 9px; }
.phrasebook summary { color: var(--paper); cursor: pointer; font-size: 12px; font-weight: 700; }
.phrasebook h4 { margin: 12px 0 6px; color: var(--faint); font-size: 11px; }
.phrasebook section button { display: grid; width: 100%; gap: 3px; padding: 8px 0; border: 0; border-bottom: 1px solid var(--line); background: transparent; color: var(--paper); text-align: left; cursor: pointer; }
.phrasebook section button span { color: var(--faint); font-size: 11px; }
</style>
