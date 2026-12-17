<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import { LogOut, Mic, MicOff, Send } from "@lucide/vue";
import HubHeader from "../components/HubHeader.vue";
import StagePoll from "../features/room/StagePoll.vue";
import CharacterPanel from "../features/room/CharacterPanel.vue";
import EvidencePanel from "../features/room/EvidencePanel.vue";
import RoomDecisions from "../features/room/RoomDecisions.vue";
import { useRoomSync } from "../features/room/useRoomSync";
import { useRoomVoice } from "../features/room/useRoomVoice";
import { exitRoom as requestExitRoom } from "../services/api";
import { useRoomStore } from "../stores/room";
import { useClueStore } from "../stores/clues";
import { useInvestigationStore } from "../stores/investigation";

const route = useRoute();
const router = useRouter();
const roomStore = useRoomStore();
const clueStore = useClueStore();
const investigationStore = useInvestigationStore();
const roomId = computed(() => String(route.params.roomId).toUpperCase());
const session = computed(() => roomStore.readSession(roomId.value));
const playerId = computed(() => session.value?.playerId || "");
const messageText = ref("");
const sending = ref(false);
const awaitingHost = ref(false);
const errorMessage = ref("");
const pendingAction = ref(null);
const wsToast = ref({ text: "", clueId: "", on: false });
const messageList = ref(null);
const composerInput = ref(null);
let toastTimer, replyTimer;
let lastQuestion = "";

function finishReply(retry = false) {
  clearTimeout(replyTimer);
  awaitingHost.value = false;
  if (retry && !messageText.value) messageText.value = lastQuestion;
  lastQuestion = "";
}

function waitForReply() {
  clearTimeout(replyTimer);
  awaitingHost.value = true;
  replyTimer = setTimeout(() => {
    finishReply(true);
    errorMessage.value = "回复等待超时，请查看消息记录后再试。";
    void syncRoom();
  }, 42000);
}

const {
  roomSocket, room, players, character, gameState, messages, loading, connectionState,
  voteStatus, peerReview, stageAnnouncementPending, now, formattedTime,
  applyGame, syncRoom, applyVote, applyReview, addMessage,
} = useRoomSync({
  roomId, playerId,
  onLobby: () => router.replace(`/lobby/${roomId.value}`),
  onReply: finishReply,
  onQuestionSync(pending, history) {
    if (!pending && !awaitingHost.value) return;
    const latest = history?.findLast(m => m.type === "PLAYER_PRIVATE_MESSAGE" || m.reply);
    if (pending) {
      lastQuestion = latest?.content || lastQuestion;
      waitForReply();
    } else finishReply(!latest?.reply);
  },
  onError(message, retry) {
    if (retry && awaitingHost.value) finishReply(true);
    errorMessage.value = message;
  },
  onClues(added) {
    const first = clueStore.clueOf(added[0]);
    flashToast(first?.visibility === "public" ? "公开线索已同步全员" : "新线索只进你的墙", added.join("、"));
  },
});
const { remoteAudioContainer, muted, voiceEnabled, onlineVoiceCount, currentSpeakingPlayer,
  speakingPosition, getPlayerVoiceStatus, toggleMuted, startVoice } = useRoomVoice(roomSocket, playerId, players, errorMessage);

const script = computed(() => roomStore.getScript(room.value?.script_id));
const themeVars = computed(() => roomStore.getThemeVars(script.value));
const stageNames = {
  waiting: "等待入席",
  role_selection: "角色分配",
  intro: "自我介绍",
  investigation: "搜证 · Investigation",
  discussion: "讨论推理",
  voting: "最终投票",
  ending: "最终复盘",
};
const stageName = computed(() => stageNames[gameState.value?.stage_id] || "等待主持人");
const stageTasks = {
  intro: "请用角色身份介绍公开信息，不要透露角色卡上的秘密。你也可以在对话框里向主持人提问。",
  investigation: "先点地点，再点物品。点击只会把中文句子填进输入框，发送后才会交给后端与 AI 主持人判定。",
  discussion: "分享线索、质疑观点并整理最终推理。搜证已经结束，但仍可以向主持人提问或提交推理。",
  voting: "选择你认为最合理的最终答案，并完成一次投票。当前阶段不能继续搜证。",
  ending: "听主持人还原完整经过、公布投票结果，并说明每位角色的最终命运。",
};
const currentStageTask = computed(() =>
  stageTasks[gameState.value?.stage_id] || "等待主持人宣布下一步安排。",
);
const canExitRoom = computed(() => Boolean(room.value));
const readingProps = computed(() => ({
  vocabulary: character.value?.vocabulary || [],
  translations: character.value?.translations,
}));
const canInvestigate = computed(() => gameState.value?.stage_id === "investigation");
const connectionLabel = computed(() =>
  connectionState.value === "online"
    ? `已连接 · ${onlineVoiceCount.value} 人在线`
    : "正在重连",
);
const hostName = computed(() => roomStore.getDmName(script.value));
const scriptName = computed(() => roomStore.getDisplayName(script.value));
const hostAvatarUrl = computed(() =>
  roomStore.getAssetUrl(script.value, script.value?.agent_profile?.avatar),
);

function flashToast(text, clueId = "") {
  wsToast.value = { text, clueId, on: true };
  if (toastTimer) window.clearTimeout(toastTimer);
  toastTimer = window.setTimeout(() => {
    wsToast.value = { ...wsToast.value, on: false };
  }, 3400);
}

function clueChipLabel(clueId) {
  const clue = clueStore.clueOf(clueId);
  if (clue) return `◆ ${clueStore.clueTitle(clue)} · ${clue.title}`;
  return `◆ 线索卡 ${String(clueId).replace("clue_", "#")}`;
}

function messageWho(message) {
  if (message.type === "PLAYER_PRIVATE_MESSAGE") return "你 · 私信主持人";
  if (message.channel === "PUBLIC_MESSAGE") return "主持人 · 公开";
  return "主持人 · 仅你可见";
}

function messageKind(message) {
  return message.type === "PLAYER_PRIVATE_MESSAGE" ? "me" : "dm";
}

// 搜证的句子由前端先补进聊天流，主持人的描述随后由 WebSocket 送达。
function addLocalPlayerMessage(content) {
  addMessage({
    id: `local-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`,
    type: "PLAYER_PRIVATE_MESSAGE",
    channel: "PRIVATE_MESSAGE",
    content,
    created_at: new Date().toISOString(),
  });
}

function armSentence(sentence, action = null) {
  messageText.value = sentence;
  pendingAction.value = action;
  nextTick(() => composerInput.value?.focus());
}

function armEnterLocation(location) {
  if (!canInvestigate.value) return;
  armSentence(`我想进入${location.name_zh}看看。`, {
    kind: "enter",
    locationId: location.id,
  });
}

function armInspectObject(location, object) {
  if (!canInvestigate.value) return;
  armSentence(`我想检查${object.name_zh}。`, {
    kind: "inspect",
    locationId: location.id,
    objectId: object.id,
    objectName: object.name_zh,
  });
}

async function runArmedAction(action) {
  if (action.kind === "enter") {
    await investigationStore.enter(roomId.value, playerId.value, action.locationId);
    return;
  }
  await investigationStore.inspect(
    roomId.value,
    playerId.value,
    action.locationId,
    action.objectId,
    action.objectName,
  );
}

async function sendMessage() {
  const content = messageText.value.trim();
  if (!content || sending.value || (awaitingHost.value && !pendingAction.value)) return;

  const action = pendingAction.value;
  if (action) {
    sending.value = true;
    errorMessage.value = "";
    pendingAction.value = null;
    messageText.value = "";
    addLocalPlayerMessage(content);
    try {
      await runArmedAction(action);
    } catch (error) {
      errorMessage.value = error.message;
    } finally {
      sending.value = false;
    }
    return;
  }

  if (connectionState.value !== "online") {
    errorMessage.value = "连接尚未恢复，请稍后再试。";
    return;
  }

  sending.value = true;
  errorMessage.value = "";
  const sent = roomSocket.sendJson({
    type: "PLAYER_PRIVATE_MESSAGE",
    content,
  });

  if (sent) {
    lastQuestion = content;
    messageText.value = "";
    waitForReply();
  } else errorMessage.value = "连接尚未恢复，请稍后再试。";
  sending.value = false;
}

async function leaveRoom() {
  if (!playerId.value || !canExitRoom.value) return;

  errorMessage.value = "";
  try {
    if (room.value?.status === "waiting" || room.value?.status === "ended") {
      await requestExitRoom(roomId.value, playerId.value);
    }
    roomSocket?.close();
    roomStore.clearSession();
    await router.replace("/");
  } catch (error) {
    errorMessage.value = error.message;
  }
}

function formatMessageTime(value) {
  if (!value) return "";
  return new Intl.DateTimeFormat("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
  }).format(new Date(value));
}

watch(() => messages.value.length, () => {
  if (messageList.value) messageList.value.scrollTop = messageList.value.scrollHeight;
}, { flush: "post" });
watch(() => gameState.value?.stage_started_at, (_, previous) => {
  if (previous) {
    finishReply();
    if (pendingAction.value) messageText.value = "";
    pendingAction.value = null;
  }
});

onMounted(() => {
  if (!playerId.value) return;
  if (!roomStore.scripts.length) roomStore.loadScripts().catch(error => { errorMessage.value = error.message; });
});
watch(() => Boolean(room.value), ready => {
  if (ready) void startVoice();
});
onBeforeUnmount(() => {
  clearTimeout(toastTimer);
  clearTimeout(replyTimer);
});
</script>

<template>
  <div class="hub" :style="themeVars">
    <div class="hub-inner">
      <HubHeader
        compact
        :title="`${roomId} · ${scriptName}`"
        :subtitle="`ROOM ${roomId} · ${stageName}`"
      >
        <template #actions>
          <span class="pill"><span class="dot"></span>{{ connectionLabel }}</span>
        </template>
      </HubHeader>

      <div v-if="room" class="stagebar">
        <span>当前阶段 <b class="gold">{{ stageName }}</b></span>
        <span>剩余 <span class="clock">{{ formattedTime }}</span></span>
        <span>线索 <b class="gold">{{ clueStore.count }}</b> 条</span>
        <div class="right">
          <StagePoll
            v-if="session?.stageVoteToken && gameState"
            :session="session"
            :game="gameState"
            :stage-name="stageName"
            :now="now"
            @state="applyGame"
            @refresh="syncRoom"
          />
          <button class="btn-ghost" type="button" @click="toggleMuted">
            <MicOff v-if="!voiceEnabled || muted" :size="13" />
            <Mic v-else :size="13" />
            {{ !voiceEnabled ? "开启麦克风" : muted ? "已静音" : "麦克风开启" }}
          </button>
          <span class="pill">语音 · {{ onlineVoiceCount }} 人在场</span>
          <button v-if="canExitRoom" class="btn-ghost" type="button" @click="leaveRoom">
            <LogOut :size="13" />离开房间
          </button>
        </div>
      </div>

      <p v-if="errorMessage" class="alert" style="margin: 14px 26px 0">{{ errorMessage }}</p>

      <main v-if="loading" class="loader"><i></i></main>

      <main v-else-if="!room" class="card" style="margin: 22px 26px; padding: 26px">
        <p class="overline">无法进入房间</p>
        <h3 style="font-family: var(--serif); margin: 6px 0 12px">{{ errorMessage || "房间不存在" }}</h3>
        <RouterLink class="btn-main" style="display: inline-block" to="/">返回剧本大厅</RouterLink>
      </main>

      <main v-else class="game">
        <CharacterPanel :character="character" :players="players" :session="session" :script="script"
          :reading-props="readingProps" :get-player-voice-status="getPlayerVoiceStatus" />

        <section class="pane chat">
          <div class="dm-head">
            <div class="ava">
              <img v-if="hostAvatarUrl" :src="hostAvatarUrl" :alt="hostName" />
              <template v-else>幕</template>
            </div>
            <div style="flex: 1">
              <b>{{ hostName }}</b>
              <span>● 主持中 · {{ stageName }}</span>
            </div>
            <span class="pill" style="font-size: 10.5px">AI DM</span>
          </div>

          <div class="speak">
            <span class="dot" style="width: 7px; height: 7px"></span>
            当前发言者
            <b>{{ currentSpeakingPlayer
              ? `${currentSpeakingPlayer.name} · ${currentSpeakingPlayer.character_name || "角色未公开"}`
              : "等待玩家发言" }}</b>
            <span v-if="currentSpeakingPlayer" style="margin-left: auto; color: var(--faint)">
              第 {{ speakingPosition }} / {{ players.length }} 位
            </span>
          </div>

          <div class="mission"><b>{{ stageName }}</b>{{ currentStageTask }}</div>

          <div ref="messageList" class="msgs">
            <div v-if="stageAnnouncementPending" class="msg sys">
              <div class="who">STAGE</div>
              <div class="bub">进入{{ stageName }}。{{ gameState?.stage_description || "阶段已经切换。" }}主持人正在宣布本阶段安排。</div>
            </div>

            <div v-if="!messages.length && !stageAnnouncementPending" class="empty">
              <strong>主持人正在准备。</strong>
              <span>你可以询问角色信息，或向主持人提交推理。</span>
            </div>

            <article
              v-for="message in messages"
              :key="message.id"
              class="msg"
              :class="messageKind(message)"
            >
              <div class="who">{{ messageWho(message) }} · {{ formatMessageTime(message.created_at) }}</div>
              <div class="bub">{{ message.content }}<br v-if="message.clue_ids?.length" /><span
                v-for="clueId in message.clue_ids"
                :key="`${message.id}-${clueId}`"
                class="chip-clue"
              >{{ clueChipLabel(clueId) }}</span></div>
            </article>

            <div v-if="awaitingHost" class="thinking">主持人正在回复<i></i><i></i><i></i></div>

            <RoomDecisions :game-state="gameState" :vote-status="voteStatus" :peer-review="peerReview"
              :messages="messages" :session="session" :script="script" :connection-state="connectionState"
              @error="errorMessage = $event" @voted="applyVote" @reviewed="applyReview" />
          </div>

          <div class="composer">
            <div class="filled">
              <textarea
                id="host-message"
                ref="composerInput"
                v-model="messageText"
                maxlength="1000"
                rows="2"
                placeholder="输入你想对主持人说的话…"
                @keydown.enter.exact.prevent="sendMessage"
              ></textarea>
              <button
                class="send"
                type="button"
                title="发送"
                :disabled="!messageText.trim() || sending || (awaitingHost && !pendingAction)"
                @click="sendMessage"
              ><Send :size="17" /></button>
            </div>
            <p class="tip">
              <template v-if="pendingAction">
                <b>● 中文已填入</b> · 发送后由后端按地点与物品执行，主持人的描述只回给你
              </template>
              <template v-else-if="messageText">
                <b>● 已填入输入框</b> · 可随意改动 · 按发送才交给后端与 AI 主持人
              </template>
              <template v-else>点地点或物品只会把句子填到这里，不发送也不请求后端；自由输入的句子交给 AI 主持人</template>
            </p>
          </div>
        </section>

        <EvidencePanel :character="character" :reading-props="readingProps" :can-investigate="canInvestigate"
          :session="session" :ws-toast="wsToast" @enter="armEnterLocation" @inspect="armInspectObject" />

        <div ref="remoteAudioContainer" hidden></div>
      </main>
    </div>
  </div>
</template>
