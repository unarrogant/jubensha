import { computed, onBeforeUnmount, onMounted, ref } from "vue";
import { WebRTCVoiceClient } from "../../services/webrtc";

export function useRoomVoice(roomSocket, playerId, players, errorMessage) {
  const remoteAudioContainer = ref(null);
  let voiceClient;
  const voiceEnabled = ref(false);
  const muted = ref(true);
  const voiceState = ref("idle");
  const voicePeers = ref({});
  const speakingPlayerIds = ref([]);

  const currentSpeakingPlayer = computed(() => {
    for (const id of [...speakingPlayerIds.value].reverse()) {
      const player = players.value.find((item) => item.id === id);
      if (player) return player;
    }
    return null;
  });
  const speakingPosition = computed(() => {
    if (!currentSpeakingPlayer.value) return 0;
    return players.value.findIndex(
      (player) => player.id === currentSpeakingPlayer.value.id,
    ) + 1;
  });
  const onlineVoiceCount = computed(() =>
    Object.values(voicePeers.value).filter(
      (peer) => peer.connectionState !== "offline",
    ).length + 1,
  );

  function resumeVoiceAudio() {
    void voiceClient?.resumeAudioAnalysis();
    if (remoteAudioContainer.value) {
      for (const audio of remoteAudioContainer.value.querySelectorAll("audio")) {
        audio.play().catch(() => {});
      }
    }
  }

  function attachRemoteStream(playerId, stream) {
    if (!remoteAudioContainer.value) return;
    let audio = remoteAudioContainer.value.querySelector(`[data-player-id="${playerId}"]`);
    if (!audio) {
      audio = document.createElement("audio");
      audio.autoplay = true;
      audio.dataset.playerId = playerId;
      remoteAudioContainer.value.appendChild(audio);
    }
    audio.srcObject = stream;
    audio.play().catch(() => {
      voiceState.value = "playback-blocked";
    });
  }

  function updateVoicePeer(playerId, changes) {
    if (!playerId) return;
    voicePeers.value = {
      ...voicePeers.value,
      [playerId]: {
        ...(voicePeers.value[playerId] || {}),
        id: playerId,
        ...changes,
      },
    };
  }

  function updateSpeakingPlayer(playerId, speaking) {
    if (!playerId) return;
    if (speaking) {
      speakingPlayerIds.value = [
        ...speakingPlayerIds.value.filter((id) => id !== playerId),
        playerId,
      ];
      return;
    }
    speakingPlayerIds.value = speakingPlayerIds.value.filter((id) => id !== playerId);
  }

  function getPlayerVoiceStatus(player) {
    if (speakingPlayerIds.value.includes(player.id)) {
      return { label: "发言中", tone: "live" };
    }
    if (player.id === playerId.value) {
      if (!voiceEnabled.value) return { label: "语音未开", tone: "mute" };
      return muted.value
        ? { label: "已静音", tone: "mute" }
        : { label: "麦克风开启", tone: "live" };
    }

    const peer = Object.values(voicePeers.value).find((item) => item.id === player.id);
    if (!peer || peer.connectionState === "offline") {
      return { label: "语音离线", tone: "mute" };
    }
    return peer.muted
      ? { label: "已静音", tone: "mute" }
      : { label: "麦克风开启", tone: "live" };
  }

  function publishVoiceState() {
    roomSocket?.sendJson({
      type: "VOICE_STATE",
      muted: muted.value,
    });
  }

  let disposed = false;
  async function toggleMuted() {
    if (!voiceEnabled.value) {
      if (!voiceClient || voiceState.value === "requesting") return;

      errorMessage.value = "";
      voiceState.value = "requesting";
      try {
        await voiceClient.start({ muted: false });
        if (disposed) return voiceClient.close();
        voiceEnabled.value = true;
        muted.value = false;
        voiceState.value = "ready";
        publishVoiceState();
      } catch (error) {
        voiceState.value = "unavailable";
        errorMessage.value = `浏览器无法连接语音：${error.message}`;
      }
      return;
    }

    muted.value = !muted.value;
    voiceClient?.setMuted(muted.value);
    void voiceClient?.resumeAudioAnalysis();
    publishVoiceState();

    if (!muted.value && remoteAudioContainer.value) {
      for (const audio of remoteAudioContainer.value.querySelectorAll("audio")) {
        audio.play().catch(() => {});
      }
    }
  }

  function prepareVoice() {
    muted.value = true;
    voiceState.value = "requesting";
    voiceClient = new WebRTCVoiceClient({
      websocket: roomSocket,
      playerId: playerId.value,
      onRemoteStream: attachRemoteStream,
      onSpeakingChange: updateSpeakingPlayer,
      onPeerState: (playerId, state) => {
        updateVoicePeer(playerId, { connectionState: state });
        if (state === "connected") voiceState.value = "connected";
      },
    });
  }

  function resetPeers() {
    for (const id of Object.keys(voicePeers.value)) voiceClient?.closePeer(id);
    voicePeers.value = {};
    speakingPlayerIds.value = [];
    remoteAudioContainer.value?.replaceChildren();
  }

  roomSocket.on("open", () => {
    if (voiceEnabled.value) publishVoiceState();
  });
  roomSocket.on("close", resetPeers);
  roomSocket.on("message", async event => {
    if (event.type === "TURN_CREDENTIALS") voiceClient?.setTurnCredentials(event);
    if (event.type === "VOICE_PEERS") {
      for (const player of event.players || []) {
        updateVoicePeer(player.id, {
          name: player.name,
          muted: player.muted,
          connectionState: "online",
        });
      }
    } else if (event.type === "VOICE_PEER_JOINED") {
      updateVoicePeer(event.player_id, {
        name: event.player_name,
        muted: event.muted,
        connectionState: "online",
      });
    } else if (event.type === "VOICE_STATE_CHANGED") {
      updateVoicePeer(event.player_id, {
        name: event.player_name,
        muted: event.muted,
      });
    } else if (event.type === "VOICE_PEER_LEFT") {
      updateSpeakingPlayer(event.player_id, false);
      updateVoicePeer(event.player_id, {
        name: event.player_name,
        muted: true,
        connectionState: "offline",
      });
    }
    if (voiceClient) {
      try {
        await voiceClient.handleSignalMessage(event);
      } catch (error) {
        errorMessage.value = `语音连接失败：${error.message}`;
      }
    }
  });

  async function startVoice() {
    try {
      await voiceClient.start({ muted: true });
      if (disposed) return voiceClient.close();
      voiceEnabled.value = true;
      publishVoiceState();
      if (voiceState.value !== "connected") voiceState.value = "ready";
    } catch (error) {
      voiceEnabled.value = false;
      voiceState.value = "unavailable";
      errorMessage.value = `浏览器无法连接语音：${error.message}`;
    }
  }

  prepareVoice();
  onMounted(() => window.addEventListener("pointerdown", resumeVoiceAudio, { passive: true }));
  onBeforeUnmount(() => {
    disposed = true;
    window.removeEventListener("pointerdown", resumeVoiceAudio);
    voiceClient?.close();
  });
  return { remoteAudioContainer, muted, voiceEnabled, onlineVoiceCount, currentSpeakingPlayer,
    speakingPosition, getPlayerVoiceStatus, toggleMuted, startVoice };
}
