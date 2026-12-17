<script setup>
import { ref, watch } from "vue";

const props = defineProps({ translation: String });
const expanded = ref(false);
watch(() => props.translation, () => { expanded.value = false; });
</script>

<template>
  <template v-if="translation">
    <button
      type="button"
      class="translate-toggle"
      :aria-expanded="expanded"
      :aria-label="expanded ? '收起本段译文' : '翻译本段'"
      @click.stop="expanded = !expanded"
    >译</button>
    <span v-if="expanded" class="paragraph-translation" lang="zh-CN">{{ translation }}</span>
  </template>
</template>

<style scoped>
button.translate-toggle {
  display: inline-grid;
  place-items: center;
  margin-inline-start: 5px;
  vertical-align: middle;
  width: 25px;
  height: 24px;
  padding: 0;
  font: 12px/1 var(--sans);
  color: var(--acc-soft);
  background: var(--wash);
  border: 1px solid var(--acc-line);
  border-radius: 6px;
}
.translate-toggle:hover,
.translate-toggle[aria-expanded="true"] {
  color: var(--bg);
  background: var(--acc-soft);
}
.translate-toggle:focus-visible {
  outline: 2px solid var(--acc-soft);
  outline-offset: 2px;
}
.paragraph-translation {
  display: block;
  margin: 6px 0;
  padding: 6px 9px;
  border-inline-start: 2px solid var(--acc);
  border-radius: 0 5px 5px 0;
  background: var(--wash);
  color: var(--ink);
  font: 12px/1.75 var(--sans);
  overflow-wrap: anywhere;
}
</style>
