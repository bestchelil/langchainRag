import { ref } from "vue";
import { defineStore } from "pinia";

export const useCommandPaletteStore = defineStore("commandPalette", () => {
  const open = ref(false);
  const initialQuery = ref("");

  function openPalette(query = "") {
    initialQuery.value = query;
    open.value = true;
  }

  function closePalette() {
    open.value = false;
  }

  return { open, initialQuery, openPalette, closePalette };
});
