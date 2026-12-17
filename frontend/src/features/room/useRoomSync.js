import { computed, ref, onBeforeUnmount, onMounted } from "vue";
import { getRoomSync } from "../../services/api";
import { RoomWebSocket, SYNC_INTERVAL } from "../../services/websocket";
import { useClueStore } from "../../stores/clues";
import { useInvestigationStore } from "../../stores/investigation";
import { acceptsGame, clockText, mergeMessages } from "./roomState";
import { useStageSpeech } from "./useStageSpeech";

export function useRoomSync({ roomId, playerId, onLobby, onError, onClues, onReply, onQuestionSync }) {
  const roomSocket = new RoomWebSocket({ roomId: roomId.value, playerId: playerId.value });
  const clueStore = useClueStore();
  const investigationStore = useInvestigationStore();
  const speakStage = useStageSpeech(roomId);
  const room = ref(null);
  const players = ref([]);
  const character = ref(null);
  const gameState = ref(null);
  const messages = ref([]);
  const loading = ref(true);
  const connectionState = ref("connecting");
  const voteStatus = ref({ candidates: [] });
  const peerReview = ref({ candidates: [], best_speakers: [], best_reasoners: [] });
  const now = ref(Date.now());
  const formattedTime = computed(() => clockText(gameState.value?.stage_deadline, now.value));
  const stageAnnouncementPending = computed(() => Boolean(gameState.value && room.value?.status === "playing" &&
    !messages.value.some(m => m.channel === "PUBLIC_MESSAGE" && !m.clue_ids?.length &&
      Date.parse(m.created_at) >= Date.parse(gameState.value.stage_started_at))));
  let offset = 0;
  let syncKey = "";
  let changes = 0;
  let disposed = false;
  let checking = false;
  let checkAgain = false;
  let clock, watchdog, initialWait;

  function calibrate(timestamp, latency = 0) {
    const server = Date.parse(timestamp);
    if (Number.isFinite(server)) offset = server + latency - Date.now();
    now.value = Date.now() + offset;
  }

  function applyGame(next) {
    if (!acceptsGame(gameState.value, next)) return false;
    changes++;
    const switched = next.stage_started_at !== gameState.value?.stage_started_at;
    gameState.value = next;
    if (room.value) room.value.status = next.room_status;
    calibrate(next.server_time);
    if (switched) speakStage(next);
    return true;
  }

  function applyProgress(data) {
    if (!data) return;
    if (data.investigation && gameState.value?.stage_id === "investigation") {
      investigationStore.applyLocations(data.investigation);
    }
    if (data.clues) {
      const added = clueStore.applyClues(roomId.value, playerId.value, data.clues);
      if (added.length) onClues(added);
    }
  }

  function applyVote(update) {
    changes++;
    voteStatus.value = { ...voteStatus.value, ...update,
      vote_count: Math.max(voteStatus.value.vote_count || 0, update.vote_count || 0) };
  }

  function applyReview(update) {
    changes++;
    peerReview.value = { ...peerReview.value, ...update,
      submitted_count: Math.max(peerReview.value.submitted_count || 0, update.submitted_count || 0),
      results_revealed: peerReview.value.results_revealed || update.results_revealed };
  }

  function applySnapshot(data, latency = 0) {
    if (data.room?.status === "waiting") return onLobby();
    if (data.room) {
      if (!applyGame(data.game)) return;
      room.value = data.room;
      players.value = data.players;
      character.value = data.character;
      messages.value = mergeMessages(messages.value, data.messages);
      applyProgress(data);
      if (data.vote) applyVote(data.vote);
      if (data.peer_review) applyReview(data.peer_review);
      loading.value = false;
      clearTimeout(initialWait);
    }
    syncKey = data.sync_key;
    calibrate(data.server_time, latency);
  }

  // A socket event during a check takes precedence over an older HTTP response.
  async function syncRoom(force = true) {
    if (disposed) return;
    if (checking) { checkAgain ||= force; return; }
    checking = true;
    const version = changes;
    const start = Date.now();
    try {
      const data = await getRoomSync(roomId.value, playerId.value, force ? "" : syncKey);
      if (disposed) return;
      if (version === changes) applySnapshot(data, (Date.now() - start) / 2);
      else if (force && data.room) checkAgain = true;
    } catch (error) {
      if (!disposed && version === changes) {
        loading.value = false;
        onError(error.message);
      }
    } finally {
      checking = false;
      if (checkAgain) { checkAgain = false; void syncRoom(); }
    }
  }

  function addMessage(message) {
    messages.value = mergeMessages(messages.value, [message]);
  }

  roomSocket.on("close", () => { connectionState.value = "reconnecting"; });
  roomSocket.on("message", event => {
    switch (event.type) {
      case "ROOM_SYNC":
        connectionState.value = "online";
        applySnapshot(event);
        onQuestionSync(event.question_pending, event.messages);
        break;
      case "LOBBY_UPDATED":
      case "GAME_STARTED":
        if (event.room?.status === "waiting") return onLobby();
        if (event.players) players.value = event.players;
        if (!room.value) void syncRoom();
        break;
      case "STAGE_CHANGED":
        if (applyGame(event.game)) void syncRoom();
        break;
      case "STAGE_POLL_UPDATED":
      case "VOTE_OPENED":
      case "GAME_ENDED":
        if (applyGame(event.game) && event.type === "GAME_ENDED") void syncRoom();
        break;
      case "VOTE_UPDATED":
        applyVote({ vote_count: event.vote_count, required_votes: event.required_votes });
        break;
      case "PEER_REVIEW_UPDATED":
        applyReview(event);
        if (event.results_revealed) void syncRoom();
        break;
      case "CHAT_MESSAGE":
      case "PUBLIC_MESSAGE":
      case "PRIVATE_MESSAGE":
        changes++;
        addMessage(event.message);
        if (event.reply) onReply();
        applyProgress(event.progress);
        if (event.clue && !clueStore.clueOf(event.clue.id)) {
          applyProgress({ clues: [...clueStore.clues, event.clue] });
        } else if (event.message.clue_ids?.some(id => !clueStore.clueOf(id))) {
          void syncRoom();
        }
        break;
      case "ERROR":
        onError(event.message, event.retry_question);
        if (event.retry_question) void syncRoom();
        break;
    }
  });

  onMounted(() => {
    if (!playerId.value) {
      loading.value = false;
      onError("请使用加入房间时的标签页，或先从大厅加入房间。");
      return;
    }
    roomSocket.connect();
    initialWait = setTimeout(() => void syncRoom(), 3000);
    clock = setInterval(() => { now.value = Date.now() + offset; }, 1000);
    watchdog = setInterval(() => void syncRoom(false), SYNC_INTERVAL);
  });
  onBeforeUnmount(() => {
    disposed = true;
    clearTimeout(initialWait);
    clearInterval(clock);
    clearInterval(watchdog);
    roomSocket.close();
    investigationStore.reset();
    clueStore.reset();
  });
  return { roomSocket, room, players, character, gameState, messages, loading, connectionState, voteStatus,
    peerReview, stageAnnouncementPending, now, formattedTime, applyGame, syncRoom, applyVote, applyReview, addMessage };
}
