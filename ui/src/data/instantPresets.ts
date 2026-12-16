export interface QuickCommand {
  id: string;
  label: string;
  command: string;
  hint: string;
}

/**
 * Zero-model instant commands executed directly by `src/freefall/instant.py`
 * with sub-50 ms latency and no API calls.
 */
export const INSTANT_PRESETS: readonly QuickCommand[] = [
  { id: "scroll-down", label: "向下滚动", command: "向下滚动", hint: "免模型即时滚动" },
  { id: "scroll-up", label: "向上滚动", command: "向上滚动", hint: "免模型即时滚动" },
  { id: "again", label: "再来一次", command: "再来一次", hint: "15 秒内重复上次滚动" },
  { id: "next-tab", label: "下一标签", command: "下一个标签页", hint: "Ctrl+Tab" },
  { id: "new-tab", label: "新建标签", command: "新建标签页", hint: "Ctrl+T" },
  { id: "zoom-in", label: "放大", command: "放大", hint: "Ctrl+=" },
  { id: "zoom-out", label: "缩小", command: "缩小", hint: "Ctrl+-" },
  { id: "copy", label: "复制", command: "复制", hint: "Ctrl+C" },
  { id: "paste", label: "粘贴", command: "粘贴", hint: "Ctrl+V" },
  { id: "undo", label: "撤销", command: "撤销", hint: "Ctrl+Z" },
];
