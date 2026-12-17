<script setup>
import { computed, ref, watch } from "vue";
import { useRoomStore } from "../../stores/room";
import { castVote, submitPeerReview } from "../../services/api";

const props = defineProps({
  gameState: Object, voteStatus: Object, peerReview: Object, messages: Array,
  session: Object, script: Object, connectionState: String,
});
const emit = defineEmits(["error", "voted", "reviewed"]);
const roomStore = useRoomStore();
const selectedSuspectId = ref("");
const submittingVote = ref(false);
const selectedBestSpeakerId = ref("");
const selectedBestReasonerId = ref("");
const submittingPeerReview = ref(false);

watch(() => props.voteStatus.suspect_id, id => { if (id) selectedSuspectId.value = id; }, { immediate: true });
watch(() => props.peerReview, review => {
  if (review.best_speaker_id) selectedBestSpeakerId.value = review.best_speaker_id;
  if (review.best_reasoner_id) selectedBestReasonerId.value = review.best_reasoner_id;
}, { immediate: true });

const endingData = computed(() => props.gameState?.ending || null);
const endingVoteRows = computed(() => {
  const ending = endingData.value;
  if (!ending) return [];
  // 选项式投票（如 nian-beast）的票数是选项 id，先并进名字表，避免直接显示原始 id。
  const names = {
    ...Object.fromEntries(
      (ending.character_fate_list || []).map((item) => [item.character_id, item.character_name]),
    ),
    ...(ending.vote_option_names || {}),
  };
  return Object.entries(ending.vote_counts || {})
    .map(([characterId, count]) => ({
      characterId,
      characterName: names[characterId] || characterId,
      count,
    }))
    .sort((left, right) => right.count - left.count);
});
const endingTruth = computed(() => endingData.value?.truth_reveal || []);
const endingFates = computed(() => endingData.value?.character_fate_list || []);
const endingStory = computed(() => {
  const finalMessage = [...props.messages]
    .reverse()
    .find(
      (message) =>
        message.channel === "PUBLIC_MESSAGE" && !message.clue_ids?.length &&
        Date.parse(message.created_at) >= Date.parse(props.gameState?.stage_started_at) &&
        typeof message.content === "string" &&
        message.content.trim(),
    );

  return (
    finalMessage?.content ||
    endingData.value?.narrative ||
    "主持人正在准备本局最终真相。"
  );
});

async function submitVote() {
  if (submittingVote.value || props.voteStatus.has_voted || !selectedSuspectId.value) return;
  submittingVote.value = true;
  const { roomId, playerId } = props.session;
  const suspect = selectedSuspectId.value;
  try {
    const result = await castVote(roomId, playerId, suspect);
    emit("voted", { ...result, has_voted: true, suspect_id: suspect });
  } catch (error) {
    emit("error", error.message);
  } finally {
    submittingVote.value = false;
  }
}

async function submitPeerReviewVotes() {
  if (submittingPeerReview.value || props.peerReview.has_submitted) return;
  submittingPeerReview.value = true;
  const { roomId, playerId } = props.session;
  try {
    const result = await submitPeerReview(roomId, playerId, selectedBestSpeakerId.value, selectedBestReasonerId.value);
    emit("reviewed", { ...result, has_submitted: true });
  } catch (error) {
    emit("error", error.message);
  } finally {
    submittingPeerReview.value = false;
  }
}
</script>

<template>
  <section
    v-if="gameState?.stage_id === 'voting' && gameState.vote_open"
    class="panel"
  >
    <p class="overline" style="margin: 0">最终投票</p>
    <h3>选择你的最终判断</h3>
    <p class="help">请选择你认为最合理的最终答案。每名玩家只能投票一次。</p>
    <div class="opts">
      <label
        v-for="(candidate, index) in voteStatus.candidates"
        :key="candidate.suspect_id"
        class="opt"
        :class="{ sel: selectedSuspectId === candidate.suspect_id }"
      >
        <input
          v-model="selectedSuspectId"
          type="radio"
          name="suspect"
          :value="candidate.suspect_id"
          :disabled="voteStatus.has_voted || submittingVote"
        />
        <span v-if="candidate.kind === 'option'" class="ava">{{ index + 1 }}</span>
        <span v-else class="ava">
          <img
            v-if="roomStore.getAssetUrl(script, candidate.avatar)"
            :src="roomStore.getAssetUrl(script, candidate.avatar)"
            :alt="candidate.character_name || candidate.player_name"
          />
          <template v-else>{{ (candidate.character_name || candidate.player_name || "?").slice(0, 1) }}</template>
        </span>
        <span class="who">
          <b>{{ candidate.character_name || "未命名角色" }}</b>
          <span>{{ candidate.player_name || "未知玩家" }}</span>
        </span>
      </label>
    </div>
    <button
      class="btn-main"
      type="button"
      :disabled="!selectedSuspectId || voteStatus.has_voted || submittingVote || connectionState !== 'online'"
      @click="submitVote"
    >{{ voteStatus.has_voted ? "已提交投票" : submittingVote ? "提交中…" : "确认投票" }}</button>
    <div class="progress-row">
      <div class="track">
        <i :style="{ width: `${Math.min(100, voteStatus.vote_count / Math.max(1, voteStatus.required_votes) * 100)}%` }"></i>
      </div>
      <span>{{ voteStatus.vote_count }} / {{ voteStatus.required_votes }}</span>
      <span v-if="voteStatus.has_voted">你的投票已记录。</span>
    </div>
  </section>

  <section v-if="endingData" class="panel">
    <p class="overline" style="margin: 0">最终复盘</p>
    <h3>真相与最终结局</h3>
    <div v-for="row in endingVoteRows" :key="row.characterId" class="row">
      <span>{{ row.characterName }}</span><b>{{ row.count }} 票</b>
    </div>
    <p v-if="endingData.suspect_name" class="help" style="margin-top: 10px">
      本局票数最高的选择是 {{ endingData.suspect_name }}。
    </p>
    <p class="help">{{ endingStory }}</p>
    <ol
      v-if="endingTruth.length"
      class="help"
      style="padding-left: 18px; margin: 8px 0"
    >
      <li v-for="truth in endingTruth" :key="truth">{{ truth }}</li>
    </ol>
    <div v-for="fate in endingFates" :key="fate.character_id" class="fate">
      <b>{{ fate.character_name }}</b>
      <p>{{ fate.fate }}</p>
    </div>
  </section>

  <section v-if="endingData" class="panel" style="margin-top: 12px">
    <p class="overline" style="margin: 0">Peer Review</p>
    <h3>给同场玩家一票</h3>
    <template v-if="!peerReview.has_submitted">
      <p class="help">每个奖项选择一名玩家。不能投给自己，提交后不能修改。</p>
      <div class="opts">
        <label class="field" style="gap: 6px">
          <span>最佳发言者</span>
          <select v-model="selectedBestSpeakerId">
            <option value="" disabled>请选择玩家</option>
            <option
              v-for="candidate in peerReview.candidates"
              :key="`speaker-${candidate.player_id}`"
              :value="candidate.player_id"
            >{{ candidate.player_name }} · {{ candidate.character_name || "未知角色" }}</option>
          </select>
        </label>
        <label class="field" style="gap: 6px">
          <span>最佳推理者</span>
          <select v-model="selectedBestReasonerId">
            <option value="" disabled>请选择玩家</option>
            <option
              v-for="candidate in peerReview.candidates"
              :key="`reasoner-${candidate.player_id}`"
              :value="candidate.player_id"
            >{{ candidate.player_name }} · {{ candidate.character_name || "未知角色" }}</option>
          </select>
        </label>
      </div>
      <button
        class="btn-main"
        type="button"
        :disabled="!selectedBestSpeakerId || !selectedBestReasonerId || submittingPeerReview"
        @click="submitPeerReviewVotes"
      >{{ submittingPeerReview ? "提交中…" : "提交互评" }}</button>
    </template>
    <p v-else-if="!peerReview.results_revealed" class="help">
      你的互评已记录，等待其他玩家完成：{{ peerReview.submitted_count }} / {{ peerReview.required_count }}
    </p>
    <div v-else>
      <div class="row">
        <span>最佳发言者</span>
        <b>{{ peerReview.best_speakers.map((item) => item.player_name).join(" & ") }}</b>
      </div>
      <div class="row">
        <span>最佳推理者</span>
        <b>{{ peerReview.best_reasoners.map((item) => item.player_name).join(" & ") }}</b>
      </div>
    </div>
  </section>
</template>

<style scoped>
select {
  width: 100%;
  padding: 9px 11px;
  border-radius: 10px;
  border: 1px solid var(--line-2);
  background: rgba(4, 6, 11, 0.7);
  color: var(--ink);
  font-size: 12.5px;
}
</style>
