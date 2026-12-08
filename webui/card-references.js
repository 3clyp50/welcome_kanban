import { createStore } from "/js/AlpineStore.js";
import { callJsonApi, fetchApi } from "/js/api.js";

const directories = new Map();
const catalogs = new Map();

function reference(kind, label, value, path = "") {
  return { kind, label, value, path, search: `${value} ${label}`.toLowerCase() };
}

function activeToken(field) {
  const end = field.selectionStart;
  if (end !== field.selectionEnd) return null;
  const before = field.value.slice(0, end);
  const attachments = field.dataset.references === "attachments";
  const match = attachments ? before.match(/(?:^|\n)@([^\n]*)$/) : before.match(/(?:^|\s)@([^\s@]*)$/);
  if (!match || match[1].startsWith("[")) return null;
  if (attachments && !/^(?:\n|$)/.test(field.value.slice(end))) return null;
  return { query: match[1], start: end - match[1].length - 1, end, attachments };
}

function fileReferences(workdir, query) {
  const prefix = `${workdir.replace(/\/+$/, "")}/`;
  const path = query.replace(/^\.\//, "");
  if (!workdir || /^(?:agent|skill|mcp)\//i.test(query) || path.split("/").includes("..")) return [];
  const directory = prefix + path.slice(0, path.lastIndexOf("/") + 1);
  if (!directories.has(directory)) {
    directories.set(directory, (async () => {
      const response = await fetchApi(`/get_work_dir_files?path=${encodeURIComponent(directory)}`);
      if (!response?.ok) return [];
      const { data } = await response.json();
      return (data?.entries || []).flatMap(entry => {
        const absolute = `/${entry.path.replace(/^\/+/, "")}`;
        if (!absolute.startsWith(prefix) || /[\x00-\x1f\x7f]/.test(absolute)) return [];
        const label = `./${absolute.slice(prefix.length)}${entry.is_dir ? "/" : ""}`;
        return [reference(entry.is_dir ? "Folder" : "File", label, label, absolute)];
      });
    })().catch(() => []));
  }
  return directories.get(directory);
}

async function loadCatalog(board, profile_id) {
  const project_name = board.project;
  const agents = board.options.profiles.filter(profile => profile.id !== "default")
    .map(profile => reference("Agent", profile.label, `agent/${profile.id}`));
  const [skills, editor] = await Promise.allSettled([
    callJsonApi("/plugins/_skills/skills_catalog", { action: "list", project_name }),
    profile_id && callJsonApi("/plugins/_agent_editor/agent_editor", { action: "load", profile_id, project_name }),
  ]);
  const visibleSkills = (skills.value?.skills || []).filter(skill => !skill.hidden && skill.name)
    .map(skill => reference("Skill", skill.name, `skill/${skill.name}`));
  const tools = editor.value?.state?.tools;
  const policy = tools?.effective_policy;
  const servers = new Set((tools?.catalog || []).flatMap(tool => {
    const name = tool.id?.match(/^mcp:([^:]+):/)?.[1];
    const allowed = policy?.mode !== "custom" || (!policy.blocked?.includes(tool.id)
      && (policy.allowed?.includes(tool.id) || policy.mcp_default === "allow"));
    return name && tool.available !== false && allowed ? [name] : [];
  }));
  return [...agents, ...visibleSkills, ...Array.from(servers, name => reference("MCP", name, `mcp/${name}`))];
}

function catalogReferences(board) {
  const profile = board.draft.profile || board.options.orchestrator_profile;
  const key = JSON.stringify([board.project, profile]);
  if (!catalogs.has(key)) catalogs.set(key, loadCatalog(board, profile));
  return catalogs.get(key);
}

createStore("welcomeKanbanReferences", {
  field: null,
  menu: null,
  items: [],
  index: 0,
  loading: false,
  request: 0,

  close() {
    this.request++;
    this.menu?.hidePopover();
    this.field?.removeAttribute("aria-activedescendant");
    this.field = this.menu = null;
  },
  reset() {
    this.close();
    directories.clear();
    catalogs.clear();
  },
  async update(field, menu, board) {
    if (!field.dataset.references) return;
    const token = activeToken(field);
    if (!token || field !== document.activeElement) return this.close();
    const request = ++this.request;
    this.field = field;
    this.menu = menu;
    this.items = [];
    this.select(0);
    this.loading = true;
    const { left, top, bottom, width } = field.getBoundingClientRect();
    const below = window.innerHeight - bottom - 8;
    const above = below < 160 && top > below;
    Object.assign(menu.style, { left: `${left}px`, width: `${width}px`,
      top: above ? "auto" : `${bottom + 4}px`, bottom: above ? `${window.innerHeight - top + 4}px` : "auto",
      maxHeight: `${Math.min(240, above ? top - 8 : below)}px` });
    menu.showPopover();

    const [files, other] = await Promise.all([
      fileReferences(board.options.workdir || "", token.query),
      token.attachments ? [] : catalogReferences(board),
    ]);
    if (request !== this.request) return;
    const needle = token.query.toLowerCase().replace(/^\.\//, "");
    this.items = [...files, ...other].filter(item => item.search.includes(needle));
    this.loading = false;
    this.select(0);
  },
  select(index) {
    this.index = index;
    if (this.items[index]) this.field?.setAttribute("aria-activedescendant", `wkb-reference-${index}`);
    else this.field?.removeAttribute("aria-activedescendant");
  },
  keydown(event) {
    if (event.target !== this.field || event.isComposing) return;
    if (event.key === "Escape" || event.key === "Tab") {
      this.close();
      if (event.key === "Escape") event.preventDefault();
    } else if (event.key === "Enter" && this.loading) {
      event.preventDefault();
    } else if (this.items.length && ["ArrowDown", "ArrowUp", "Enter"].includes(event.key)) {
      event.preventDefault();
      if (event.key === "Enter") this.apply(this.items[this.index]);
      else {
        const delta = event.key === "ArrowDown" ? 1 : -1;
        this.select((this.index + delta + this.items.length) % this.items.length);
        this.menu.querySelector(`#wkb-reference-${this.index}`)?.scrollIntoView({ block: "nearest" });
      }
    }
  },
  apply(item) {
    const field = this.field;
    const token = field && activeToken(field);
    if (!token) return this.close();
    const suffix = field.value.slice(token.end);
    const text = token.attachments ? (item.kind === "Folder" ? `@${item.value}` : item.path)
      : `@[${item.value}]${/^\s/.test(suffix) ? "" : " "}`;
    if (field.maxLength >= 0 && field.value.length - (token.end - token.start) + text.length > field.maxLength) return;
    this.close();
    field.setRangeText(text, token.start, token.end, "end");
    field.dispatchEvent(new Event("input", { bubbles: true }));
  },
});
