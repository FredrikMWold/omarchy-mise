function application(path) {
  const parts = path.replace(/^~\/(?:\.config\/|\.local\/share\/)?/, "").split("/")
  const key = parts[0]
  const names = {
    Code: "VS Code", hypr: "Hyprland", "herdr-app": "Herdr", ".copilot": "Copilot",
    ".bashrc": "Bash", ".bash_profile": "Bash", ".blerc": "Bash", ".profile": "Shell",
    ".agents": "Agents", "starship.toml": "Starship", "mimeapps.list": "MIME",
    bin: "Scripts", btop: "btop", fontconfig: "Fontconfig"
  }
  return Object.hasOwnProperty.call(names, key) ? names[key] : key.charAt(0).toUpperCase() + key.slice(1)
}

function category(app) {
  if (["Hyprland", "Omarchy", "Fontconfig", "Icons", "Applications", "MIME", "Vicinae"].includes(app)) return "desktop"
  if (["VS Code", "Herdr", "Git", "Copilot", "Agents", "Mise"].includes(app)) return "development"
  if (["Bash", "Shell", "Kitty", "Starship", "Atuin", "Scripts", "btop"].includes(app)) return "shell"
  return "other"
}

function score(text, token) {
  const pos = text.indexOf(token)
  if (pos >= 0) return pos === 0 ? 0 : 1
  let i = -1
  for (const ch of token) {
    i = text.indexOf(ch, i + 1)
    if (i < 0) return Infinity
  }
  return 2 + i
}

function folders(items) {
  const paths = items.map(item => {
    const parts = item.name.replace(/\/$/, "").split("/")
    if (!item.directory) parts.pop()
    return parts
  })
  const common = paths[0].slice()
  for (const path of paths) {
    while (common.length && !common.every((part, i) => path[i] === part)) common.pop()
  }
  if (common.length > 1) return [common.join("/")]
  const unique = paths.map(path => path.join("/")).filter((path, i, all) => all.indexOf(path) === i)
  return unique.filter(path => !unique.some(other => other !== "~" && path.startsWith(other + "/")))
}

function sections(items, query) {
  const tokens = query.toLowerCase().trim().split(/\s+/).filter(Boolean)
  const files = items.map(item => {
    const app = application(item.name)
    const name = item.name.replace(/\/$/, "").split("/").pop()
    const text = (name + " " + app + " " + item.name).toLowerCase()
    const rank = tokens.reduce((sum, token) => sum + score(text, token), 0)
    return { item, app, name, rank }
  }).filter(file => isFinite(file.rank))
  return ["desktop", "development", "shell", "other"].map(id => {
    const members = files.filter(f => category(f.app) === id)
    const buckets = Object.create(null)
    for (const file of members) {
      if (!buckets[file.app]) buckets[file.app] = []
      buckets[file.app].push(file)
    }
    const apps = Object.keys(buckets).sort((a, b) => a.localeCompare(b))
      .map(name => ({ name, files: buckets[name], folders: folders(items.filter(item => application(item.name) === name)) }))
    const rows = []
    for (let i = 0; i < apps.length; i += 2) rows.push(apps.slice(i, i + 2))
    return { id, apps, rows, count: members.length }
  }).filter(section => section.count)
}
