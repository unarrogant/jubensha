<script setup>
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { Timer, X } from "@lucide/vue";
import { submitStagePoll } from "../../services/api";

const props = defineProps({
  session: { type: Object, required: true },
  game: { type: Object, required: true },
  stageName: { type: String, required: true },
  now: { type: Number, required: true },
});
const emit = defineEmits(["state", "refresh"]);
const choosing = ref(false);
const submitting = ref(false);
const error = ref("");
const notice = ref("");
let hideNotice;
onBeforeUnmount(() => {
  clearTimeout(hideNotice);
});

const poll = computed(() => props.game.stage_poll);
const seconds = computed(() => Math.max(0, Math.ceil((Date.parse(poll.value?.expires_at) - props.now) / 1000)));
const open = computed(() => poll.value?.status === "open" && seconds.value > 0);
const voted = computed(() => poll.value?.voted_ids.includes(props.session.playerId));
const canStart = computed(() => props.session.isHost && !open.value &&
  props.game.room_status === "playing" && Date.parse(props.game.stage_deadline) > props.now);
const nextLabel = computed(() => props.game.stage_id === "voting" ? "提前结束投票并复盘" : "提前进入下一阶段");

watch(() => props.game.stage_started_at, () => {
  choosing.value = false;
  error.value = "";
});
watch(() => poll.value?.status === "open" && !open.value ? "expired" : poll.value?.status, (status) => {
  if (!status) return;
  choosing.value = false;
  error.value = "";
  clearTimeout(hideNotice);
  notice.value = {
    passed: poll.value.action === "extend" ? "提议通过，已延长 5 分钟" : "提议通过，进入下一阶段",
    rejected: "提议未通过，原倒计时继续",
    expired: "提议超时，原倒计时继续",
  }[status] || "";
  if (notice.value) hideNotice = setTimeout(() => { notice.value = ""; }, 5000);
});

async function submit(action) {
  if (submitting.value) return;
  submitting.value = true;
  error.value = "";
  try {
    emit("state", await submitStagePoll(props.session, props.game, action));
  } catch (e) {
    error.value = e.message;
    emit("refresh");
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <div v-if="canStart || open || notice || error" class="timing">
    <button v-if="canStart" class="btn-ghost launch" type="button" :aria-expanded="choosing"
      @click="choosing = !choosing; error = ''; notice = ''">
      <Timer :size="15" />阶段投票
    </button>
    <span v-if="notice" role="status" class="result">{{ notice }}</span>
    <div v-if="open && voted" class="tally" role="status">
      {{ poll.action === 'extend' ? '延长 5 分钟' : nextLabel }} · 已投票 · {{ poll.agreed }}/{{ poll.required }} 票同意 · {{ seconds }} 秒
    </div>
    <section v-if="(choosing && canStart) || (open && !voted)" class="proposal" aria-label="阶段投票">
      <div class="heading">
        <span>{{ open ? '房主发起投票' : '发起阶段投票' }} · {{ stageName }}</span>
        <span v-if="open">{{ seconds }} 秒</span>
        <button v-else type="button" aria-label="关闭" @click="choosing = false; error = ''"><X :size="17" /></button>
      </div>
      <template v-if="open">
        <strong>{{ poll.action === 'extend' ? '当前阶段延长 5 分钟' : nextLabel }}</strong>
        <p>已有 {{ poll.agreed }} 票同意，达到 {{ poll.required }} 票即通过</p>
        <div class="actions">
          <button type="button" :disabled="submitting" @click="submit('disagree')">不同意</button>
          <button type="button" class="primary" :disabled="submitting" @click="submit('agree')">同意</button>
        </div>
      </template>
      <template v-else>
        <p>你自动投同意票。全房 {{ game.required_votes }} 人中需 {{ Math.max(2, game.required_votes - 1) }} 人同意，限时 60 秒，阶段结束时失效。</p>
        <p v-if="game.stage_id === 'voting'">提前复盘将按已提交的最终选票结算。</p>
        <div class="actions">
          <button type="button" :disabled="submitting" @click="submit('extend')">延长 5 分钟</button>
          <button type="button" :disabled="submitting" @click="submit('advance')">{{ nextLabel }}</button>
        </div>
      </template>
      <p v-if="error" role="alert">{{ error }}</p>
    </section>
  </div>
</template>

<style scoped>
.timing, .heading, .actions, .launch { display: flex; align-items: center; gap: 8px; }
.timing { flex-wrap: wrap; }
.result, .tally, .heading { color: var(--acc-soft); font-size: 12px; }
.proposal {
  position: fixed; z-index: 100; top: 105px; right: 24px;
  width: min(350px, calc(100vw - 32px)); box-sizing: border-box;
  padding: 17px; border-radius: 14px; border: 1px solid var(--acc-line);
  background: var(--bg-raise); box-shadow: 0 18px 64px #0009;
}
.heading { justify-content: space-between; margin-bottom: 12px; }
.proposal strong { font-size: 16px; color: var(--paper); }
.proposal p { margin: 8px 0 13px; line-height: 1.65; color: var(--muted); }
.proposal [role="alert"] { color: var(--warn); }
.actions button { flex: 1; min-height: 40px; padding: 6px; color: var(--ink); border: 1px solid var(--acc-line); border-radius: 9px; }
.actions .primary, .actions button:hover { background: var(--acc-soft); color: var(--bg); }
.actions button:disabled { opacity: .55; }
@media(max-width: 640px) { .proposal { top: auto; right: 16px; bottom: 18px; } }
</style>
