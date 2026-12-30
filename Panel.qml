import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import Quickshell
import qs.Commons
import qs.Commons as Commons
import qs.Ui
import "."
import "Dotfiles.js" as Dotfiles

Panel {
  id: root
  moduleName: "fredrik.mise"
  ipcTarget: "fredrik.mise"

  property var anchorItem: null
  property var hostWidget: null

  // Navigation: one view at a time, with a back stack for drill-ins.
  property string view: "home"
  property string viewArg: ""
  property var stack: []
  property var expanded: ({})
  property var choices: ({})
  property bool showAllResources: false
  property string dotQuery: ""
  property string dotApp: ""
  property bool choosingFolder: false
  property real gridOffset: 0
  readonly property var dotSections: view === "dotfiles" && snapshot
    ? Dotfiles.sections(snapshot.dotfiles, dotQuery) : []
  readonly property var dotCurrent: dotSections.reduce((all, s) => all.concat(s.apps), []).find(app => app.name === dotApp) || null

  function selectFolder(app, choose) {
    if (choose && panelFlick) gridOffset = panelFlick.contentY
    choosingFolder = choose
    dotApp = app.name
    cursorItem = null
    cursorActive = false
    if (choose) panelFlick.contentY = 0
    else Qt.callLater(function() {
      const tile = targets().find(item => item.groupKey === dotApp)
      if (!tile || !panelFlick) return
      cursorItem = tile
      cursorActive = true
      const y = tile.mapToItem(panelFlick.contentItem, 0, 0).y
      const bottom = y + tile.height + Style.space(130)
      const goal = Math.min(y, Math.max(panelFlick.contentY, bottom - panelFlick.height))
      panelFlick.contentY = Math.max(0, Math.min(panelFlick.contentHeight - panelFlick.height, goal))
    })
  }

  function editFolder(app) {
    if (app.folders.length === 1) openInEditor(app.folders[0])
    else selectFolder(app, true)
  }

  function closeFolder() {
    const key = dotApp
    const offset = choosingFolder ? gridOffset : panelFlick.contentY
    dotApp = ""
    choosingFolder = false
    Qt.callLater(function() {
      if (!panelFlick || view !== "dotfiles") return
      panelFlick.contentY = Math.max(0, Math.min(offset, panelFlick.contentHeight - panelFlick.height))
      cursorItem = targets().find(item => item.groupKey === key) || null
      cursorActive = !!cursorItem
    })
  }

  function resetDotList() {
    dotApp = ""
    choosingFolder = false
    cursorItem = null
    cursorActive = false
    if (panelFlick) panelFlick.contentY = 0
  }

  // A single highlight shared by keyboard and mouse, as in the built-in panels.
  property bool cursorActive: false
  property Item cursorItem: null

  property bool confirmOpen: false
  property string confirmMessage: ""
  property string confirmLabel: ""
  property var confirmAction: null
  // 0 = cancel, 1 = confirm; the dialog lives in lazily built content.
  property int confirmIndex: 1

  property double clock: Date.now()

  readonly property Item panelFlick: panel.loadedContent ? panel.loadedContent.panelFlick : null
  readonly property Item viewRoot: panel.loadedContent ? panel.loadedContent.viewRoot : null
  readonly property var barIdentity: hostWidget || root

  readonly property color foreground: bar ? bar.foreground : Commons.Color.foreground
  readonly property color dim: Qt.darker(foreground, 1.55)
  readonly property color accent: Commons.Color.accent
  readonly property color urgent: bar ? bar.urgent : Commons.Color.urgent
  readonly property string fontFamily: bar ? bar.fontFamily : Style.font.family

  readonly property var snapshot: Dashboard.snapshot
  readonly property var sync: Dashboard.sync
  readonly property var history: Dashboard.history
  readonly property var changes: Dashboard.changes
  readonly property var profiles: snapshot ? snapshot.profiles : []
  readonly property var review: Dashboard.reviewData
  readonly property var reviewFiles: review && review.files ? review.files : []

  Commons.Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  // Formatting -------------------------------------------------------------------

  function n(value) { return Commons.I18n.formatNumber(value) }
  function count(key, value) { return strings.tn(key, value).arg(n(value)) }

  function plain(text) {
    return String(text).replace(/[\u202f\u00a0]/g, " ")
  }

  function relTime(value) {
    var now = root.clock
    var date = new Date(value)
    if (!value || isNaN(date.getTime())) return strings.t("time.never")
    var seconds = (now - date.getTime()) / 1000
    if (seconds < 45) return strings.t("time.now")
    if (seconds < 3600) return count("time.minutes", Math.max(1, Math.round(seconds / 60)))
    var locale = Qt.locale(Commons.I18n.formatLocale)
    var time = plain(date.toLocaleTimeString(locale, Locale.ShortFormat))
    if (date.toDateString() === new Date(now).toDateString()) return time
    if (date.toDateString() === new Date(now - 86400000).toDateString()) return strings.t("time.yesterday").arg(time)
    return plain(date.toLocaleDateString(locale, Locale.ShortFormat))
  }

  function shortOrigin(url) {
    var text = String(url || "")
    if (text === "") return strings.t("sync.noOrigin")
    var match = text.match(/[:/]([^/:]+\/[^/]+?)(?:\.git)?\/?$/)
    return match ? match[1] : text
  }

  function baseName(path) {
    var parts = String(path).replace(/\/$/, "").split("/")
    return parts[parts.length - 1] || String(path)
  }

  function dirName(path) {
    var text = String(path).replace(/\/$/, "")
    var index = text.lastIndexOf("/")
    return index > 0 ? text.slice(0, index) : ""
  }

  function folderLabel(path) {
    var folder = dirName(path)
    return folder === "~" ? strings.t("path.home") : folder
  }

  function modeLabel(mode) {
    var key = "mode." + mode
    var label = strings.t(key)
    return label === key ? String(mode || strings.t("none")) : label
  }

  function scopeLabel(scope) {
    return ["common", "local", "system", "other"].indexOf(scope) >= 0 ? strings.t("scope." + scope) : scope
  }

  function isProfile(scope) {
    return profiles.indexOf(scope) >= 0
  }

  readonly property string profileLabel: profiles.length > 0
    ? strings.t("profile.withProfiles").arg(profiles.join(", ")) : strings.t("profile.commonOnly")

  function pathsCaption(items) {
    var names = items.map(function(item) { return baseName(item.path || item) })
    var shown = names.slice(0, 3).join(", ")
    return names.length > 3 ? strings.t("more").arg(shown).arg(n(names.length - 3)) : shown
  }

  function countsText(file) {
    if (file.binary) return strings.t("diff.binary")
    var parts = []
    if (file.additions > 0) parts.push("+" + n(file.additions))
    if (file.deletions > 0) parts.push("−" + n(file.deletions))
    return parts.join(" ")
  }

  // Navigation -------------------------------------------------------------------

  readonly property var reviewKinds: ({
    incoming: "incoming", outgoing: "outgoing", other: "other", local: "local",
    conflicts: "conflicts", checkpoint: "checkpoint", pathHistory: "path-history"
  })

  function go(target, argument) {
    stack = stack.concat([{ view: view, arg: viewArg }])
    enter(target, argument)
  }

  function enter(target, argument) {
    if (target === "dotfiles" && view !== "pathHistory") {
      dotQuery = ""
      resetDotList()
    }
    // The preview now lives on the Bootstrap page; keep the old view name working.
    if (target === "bootstrapRun") target = "bootstrap"
    if (target === "bootstrap") Dashboard.runPreview(false)
    view = target
    viewArg = argument === undefined || argument === null ? "" : String(argument)
    expanded = ({})
    if (target === "conflicts") choices = ({})
    cursorItem = null
    if (panelFlick) panelFlick.contentY = 0
    if (reviewKinds[target]) Dashboard.loadReview(reviewKinds[target], viewArg)
    else Dashboard.clearReview()
    if (cursorActive) Qt.callLater(selectFirst)
    if (target === "dotfiles") Qt.callLater(function() {
      if (panel.loadedContent && root.view === "dotfiles") panel.loadedContent.focusSearch()
    })
  }

  function back() {
    if (view === "dotfiles" && dotApp) {
      closeFolder()
      return true
    }
    if (stack.length === 0) return false
    var previous = stack[stack.length - 1]
    stack = stack.slice(0, -1)
    enter(previous.view, previous.arg)
    return true
  }

  function home() {
    stack = []
    enter("home")
  }

  onOpenedChanged: {
    if (!opened) {
      cancelConfirm()
      return
    }
    cursorActive = false
    home()
    clock = Date.now()
    if (!Dashboard.busy) Dashboard.refresh()
    Qt.callLater(function() { if (panel.loadedContent) panel.loadedContent.forceActiveFocus() })
  }

  // Cursor -----------------------------------------------------------------------

  function targets() {
    var found = []
    function walk(item) {
      if (!item || !item.visible) return
      if (item.cursorTarget === true) found.push(item)
      for (var i = 0; i < item.children.length; i++) walk(item.children[i])
    }
    walk(viewRoot)
    if (panel.loadedContent) walk(panel.loadedContent.footer)
    return found
  }

  function setCursor(item) {
    cursorActive = true
    cursorItem = item
  }

  function selectFirst() {
    var list = targets()
    cursorItem = list.length > 0 ? list[0] : null
    if (cursorItem) scrollIntoView(cursorItem)
  }

  function moveCursor(dy) {
    var list = targets()
    if (list.length === 0) {
      if (panelFlick) panelFlick.contentY = Math.max(0, Math.min(panelFlick.contentHeight - panelFlick.height,
        panelFlick.contentY + dy * Style.space(60)))
      return
    }
    var index = list.indexOf(cursorItem)
    if (!cursorActive || index < 0) index = dy < 0 ? list.length - 1 : 0
    else index = Math.max(0, Math.min(list.length - 1, index + dy))
    cursorActive = true
    cursorItem = list[index]
    scrollIntoView(cursorItem)
  }

  function activateCursor() {
    if (cursorActive && cursorItem && typeof cursorItem.activate === "function") cursorItem.activate()
  }

  function scrollIntoView(item) {
    if (!panelFlick || !item) return
    Qt.callLater(function() {
      if (!item || !panelFlick) return
      let ancestor = item
      while (ancestor && ancestor !== viewRoot) ancestor = ancestor.parent
      if (!ancestor) return
      var margin = Style.space(8)
      var top = item.mapToItem(panelFlick.contentItem, 0, 0).y
      var bottom = top + item.height
      var maxY = Math.max(0, panelFlick.contentHeight - panelFlick.height)
      if (top < panelFlick.contentY + margin) panelFlick.contentY = Math.max(0, top - margin)
      else if (bottom > panelFlick.contentY + panelFlick.height - margin)
        panelFlick.contentY = Math.min(maxY, bottom + margin - panelFlick.height)
    })
  }

  function toggleExpanded(path) {
    var next = Object.assign({}, expanded)
    next[path] = !next[path]
    expanded = next
  }

  function choose(path, side) {
    var next = Object.assign({}, choices)
    next[path] = side
    choices = next
  }

  // Actions ----------------------------------------------------------------------

  function ask(message, label, action) {
    confirmMessage = message
    confirmLabel = label
    confirmAction = action
    confirmIndex = 1
    confirmOpen = true
  }

  function runConfirm() {
    var action = confirmAction
    cancelConfirm()
    if (action) action()
  }

  function cancelConfirm() {
    confirmOpen = false
    confirmAction = null
  }

  function pull() {
    var token = review.token
    ask(count("confirm.pull", writeCount), strings.t("confirmButton.pull"), function() {
      Dashboard.act("pull", JSON.stringify({ token: token }))
      root.home()
    })
  }

  function resolve() {
    var token = review.token
    var others = otherPullCount
    var message = others > 0 ? count("confirm.resolveAndPull", others) : strings.t("confirm.resolve")
    ask(message, strings.t("confirmButton.resolve"), function() {
      Dashboard.act("resolve", JSON.stringify({ token: token, choices: root.choices }))
      root.home()
    })
  }

  function publish() {
    ask(strings.t("confirm.publish").arg(shortOrigin(sync.origin)), strings.t("confirmButton.publish"), function() {
      Dashboard.act("publish")
      root.home()
    })
  }

  function undo(id) {
    ask(strings.t("confirm.undo"), strings.t("confirmButton.undo"), function() { Dashboard.act("undo", String(id)) })
  }

  // Opens a tracked file or folder with the editor chosen under Omarchy defaults.
  function openInEditor(path) {
    var home = Quickshell.env("HOME")
    var target = String(path).replace(/^~(?=\/|$)/, home)
    if (target.indexOf(home + "/") !== 0 && target !== home) return
    Quickshell.execDetached(["omarchy-launch-editor", target])
    close()
  }

  function runBootstrap() {
    var token = preview.token
    ask(strings.t("confirm.bootstrap").arg(profileLabel), strings.t("confirmButton.bootstrap"), function() {
      Dashboard.act("bootstrap", token)
      if (root.panelFlick) root.panelFlick.contentY = 0
    })
  }

  // Derived content --------------------------------------------------------------

  readonly property var hero: {
    if (!snapshot) return { icon: "󰓦", color: dim, title: strings.t("hero.loading") }
    if (Dashboard.conflictCount > 0) return { icon: "󰓧", color: urgent, title: count("hero.conflicts", Dashboard.conflictCount) }
    if (Dashboard.problems.length > 0) return { icon: "󰓧", color: urgent, title: strings.t("hero.problem") }
    if (Dashboard.incomingCount > 0) return { icon: "󰅢", color: accent, title: count("hero.incoming", Dashboard.incomingCount) }
    if (Dashboard.bootstrapPending > 0) return { icon: "󰏗", color: accent, title: count("hero.bootstrap", Dashboard.bootstrapPending) }
    if (Dashboard.outgoingCount > 0) return { icon: "󰅧", color: foreground, title: count("hero.outgoing", Dashboard.outgoingCount) }
    return { icon: "󰓦", color: foreground, title: strings.t("hero.inSync") }
  }

  readonly property string heroMeta: Dashboard.fetching ? strings.t("hero.checking")
    : profileLabel + " · " + strings.t("hero.checked").arg(relTime(sync.last_fetch))

  readonly property bool hasChanges: Dashboard.conflictCount + Dashboard.incomingCount + Dashboard.outgoingCount
    + Dashboard.unsavedCount + Dashboard.bootstrapPending + Dashboard.otherCount > 0 || Dashboard.declarationsChanged

  readonly property var dotfileGroups: {
    if (!snapshot) return []
    var order = ["common"].concat(profiles).concat(["local", "system"])
    snapshot.dotfiles.forEach(function(item) { if (order.indexOf(item.scope) < 0) order.push(item.scope) })
    return order.map(function(scope) {
      return { scope: scope, items: snapshot.dotfiles.filter(function(item) { return item.scope === scope }) }
    }).filter(function(group) { return group.items.length > 0 })
  }

  readonly property var dotfileSummary: dotfileGroups.map(function(group) {
    return n(group.items.length) + " " + scopeLabel(group.scope)
  }).join(" · ")

  readonly property var kindOrder: ["setting", "package", "tool", "repo", "dotfile", "service", "systemd", "files", "accounts",
    "compose", "firewall", "login_shell", "hook", "task"]

  readonly property var resourceGroups: {
    var rows = Dashboard.resources
    var order = kindOrder.slice()
    rows.forEach(function(row) { if (order.indexOf(row.kind) < 0) order.push(row.kind) })
    return order.map(function(kind) {
      var all = Dashboard.resources.filter(function(row) { return row.kind === kind })
      return { kind: kind, total: all.length, items: rows.filter(function(row) { return row.kind === kind }) }
    }).filter(function(group) { return group.items.length > 0 })
  }

  readonly property var preview: Dashboard.bootstrapPreview
  readonly property var omarchySettings: Dashboard.resources.filter(function(row) { return row.kind === "setting" })
  readonly property var settingDrift: omarchySettings.filter(function(row) { return row.state !== "ok" })
  readonly property var previewStages: preview ? preview.stages.filter(function(stage) {
    return !root.omarchySettings.length || stage.title !== "Settings"
  }) : []
  readonly property var previewChanges: previewStages.filter(function(stage) { return stage.status === "change" })
  readonly property var previewRuns: previewStages.filter(function(stage) { return stage.status === "runs" })
  readonly property var previewSame: previewStages.filter(function(stage) { return stage.status === "same" })
  readonly property var previewWarnings: preview && preview.warnings ? preview.warnings : []
  readonly property bool previewHasChanges: previewChanges.length > 0 || settingDrift.length > 0
  readonly property int previewChangeCount: previewChanges.reduce(function(total, stage) {
    return total + Math.max(1, stage.changes.length)
  }, settingDrift.length)
  readonly property string previewTitle: !preview
    ? (Dashboard.previewError !== "" ? strings.t("bootstrap.failed") : strings.t("bootstrap.checking"))
    : previewHasChanges ? count("bootstrap.changes", previewChangeCount)
    : strings.t("bootstrap.upToDate")
  readonly property string previewCaption: {
    if (!preview) return Dashboard.previewing ? "" : profileLabel
    var parts = [strings.t("bootstrap.checked").arg(relTime(preview.checked_at))]
    if (Dashboard.previewing) parts.push(strings.t("bootstrap.refreshing"))
    else if (Dashboard.previewStale) parts.push(strings.t("bootstrap.stale"))
    return parts.join(" · ")
  }

  readonly property int resourcesMatching: Dashboard.resources.filter(function(row) { return row.state === "ok" }).length
  readonly property int resourcesOnDemand: Dashboard.resources.filter(function(row) { return row.state === "on-demand" }).length
  readonly property int resourcesAlways: Dashboard.resources.filter(function(row) { return row.state === "always" }).length

  readonly property var visibleCheckpoints: (view === "pathHistory" ? (review && review.checkpoints) || []
    : snapshot ? snapshot.checkpoints : [])
    .filter(function(item) { return !/-before$/.test(String(item.trigger || "")) })

  function kindLabel(kind) {
    var key = "kind." + kind
    var label = strings.t(key)
    return label === key ? String(kind).replace(/_/g, " ") : label
  }

  function triggerIcon(trigger) {
    return { apply: "󰅢", bootstrap: "󰏗", undo: "󰕌", rollback: "󰕌", save: "󰏫", edit: "󰏫" }[trigger] || "󰋚"
  }

  function triggerLabel(trigger) {
    var key = "trigger." + trigger
    var label = strings.t(key)
    return label === key ? String(trigger || "") : label
  }

  readonly property var actionInfo: {
    var result = Dashboard.recentAction
    if (!result) return null
    var ok = result.state === "succeeded"
    var running = result.state === "running"
    var title = running ? strings.t("result.running." + result.action)
      : result.action === "pull" && ok ? count("result.pulled", parseInt(result.message, 10) || 0)
      : strings.t("result." + result.action + "." + result.state)
    return {
      running: running, ok: ok, title: title,
      caption: running && result.action === "bootstrap" ? Dashboard.bootstrapStage || strings.t("run.rechecking")
        : !ok && !running && result.message ? result.message : relTime(result.at),
      undo: ok && (result.action === "pull" || result.action === "resolve") && result.undo ? result.undo : null
    }
  }

  readonly property var viewHeading: {
    switch (view) {
    case "incoming": return [strings.t("review.incoming"), strings.t("review.incomingCaption").arg(relTime(sync.last_fetch))]
    case "outgoing": return [strings.t("review.outgoing"), strings.t("review.outgoingCaption").arg(shortOrigin(sync.origin))]
    case "other": return [strings.t("review.other"), strings.t("review.otherCaption")]
    case "local": return [strings.t("review.local"), strings.t("review.localCaption")]
    case "conflicts": return [strings.t("review.conflicts"), strings.t("review.conflictsCaption")]
    case "checkpoint": return [strings.t("review.checkpoint").arg(viewArg.split(" ")[0]), checkpointCaption]
    case "dotfiles": return [strings.t("browse.dotfiles"), count("browse.dotfilesCount", snapshot ? snapshot.dotfiles.length : 0)
      + " · " + count("dotfiles.caption", history.tracked_files || 0)]
    case "history": return [strings.t("browse.history"), count("browse.checkpoints", history.checkpoints || 0)]
    case "pathHistory": return [baseName(viewArg), strings.t("history.pathCaption").arg(viewArg)]
    case "bootstrap": return [strings.t("browse.bootstrap"), profileLabel]
    case "configs": return [strings.t("browse.config"), strings.t("config.caption")]
    default: return ["", ""]
    }
  }

  readonly property string checkpointCaption: {
    var id = viewArg.split(" ")[0]
    var path = viewArg.indexOf(" ") > 0 ? viewArg.slice(viewArg.indexOf(" ") + 1) : ""
    var match = (snapshot ? snapshot.checkpoints : []).filter(function(item) { return String(item.id) === id })[0]
    var parts = match ? [triggerLabel(match.trigger), relTime(match.created_at)] : []
    if (path) parts.push(path)
    return parts.join(" · ")
  }

  readonly property var reviewTotals: {
    var additions = 0, deletions = 0
    reviewFiles.forEach(function(file) { additions += file.additions; deletions += file.deletions })
    return { files: reviewFiles.length, additions: additions, deletions: deletions }
  }

  readonly property int writeCount: reviewFiles.filter(function(file) {
    return ["write", "create", "delete", "permissions"].indexOf(file.action) >= 0
  }).length
  readonly property bool pullHeld: reviewFiles.some(function(file) { return file.action === "held" })
  readonly property int otherPullCount: changes.incoming.filter(function(file) {
    return file.action !== "keep" && file.action !== "skipped"
  }).length
  readonly property bool allChosen: view === "conflicts" && reviewFiles.length > 0
    && reviewFiles.every(function(file) { return !!root.choices[file.path] })

  // Expand short diffs on arrival; long ones wait for a click.
  Connections {
    target: Dashboard
    function onReviewDataChanged() {
      if (!Dashboard.reviewData || !Dashboard.reviewData.files) return
      var files = Dashboard.reviewData.files
      var lines = files.reduce(function(sum, file) { return sum + (file.lines || []).length }, 0)
      var next = ({})
      files.forEach(function(file, index) {
        if (lines <= 160 || index === 0 && (file.lines || []).length <= 120) next[file.path] = true
      })
      root.expanded = next
      if (root.cursorActive) Qt.callLater(root.selectFirst)
    }
  }

  Timer {
    interval: 30000
    running: root.opened
    repeat: true
    onTriggered: root.clock = Date.now()
  }

  // Opens straight onto a view, e.g. `omarchy-shell fredrik.mise.view open incoming`.
  ShellIpc {
    target: "fredrik.mise.view"
    function open(name: string): void {
      var separator = name.indexOf(":")
      var target = separator > 0 ? name.slice(0, separator) : name
      var argument = separator > 0 ? name.slice(separator + 1) : ""
      var views = ["home", "incoming", "outgoing", "other", "local", "conflicts", "dotfiles", "history", "bootstrap", "configs", "checkpoint", "pathHistory"]
      if (views.indexOf(target) < 0) return
      if (!root.opened) root.controller.show()
      Qt.callLater(function() {
        root.home()
        if (target !== "home") root.go(target, argument)
      })
    }
  }

  // Layout -----------------------------------------------------------------------

  KeyboardPanel {
    id: panel
    anchorItem: root.anchorItem
    owner: root.barIdentity
    bar: root.bar
    open: root.opened

    // Let clicks reach the bar directly until omacom/omarchy#16648 is fixed.
    mask: Region {
      width: panel.screenW
      height: panel.screenH
      Region {
        intersection: Intersection.Subtract
        x: panel.barPos === "right" ? panel.screenW - panel._barStripSize : 0
        y: panel.barPos === "bottom" ? panel.screenH - panel._barStripSize : 0
        width: panel.barPos === "left" || panel.barPos === "right" ? panel._barStripSize : panel.screenW
        height: panel.barPos === "top" || panel.barPos === "bottom" ? panel._barStripSize : panel.screenH
      }
    }

    focusTarget: panel.loadedContent
    contentWidth: panel.fittedContentWidth(Style.space(430))
    contentHeight: panel.fittedContentHeight(root.view === "dotfiles" ? Style.space(640) : panel.loadedContentHeight, Style.space(640))

    content: PanelKeyCatcher {
      id: keyCatcher
      property alias panelFlick: panelFlick
      property alias viewRoot: viewRoot
      property alias footer: footer
      anchors.fill: parent
      function focusSearch() { search.forceActiveFocus() }
      readonly property real headerSpace: searchBox.y + searchBox.height + Style.space(12)
      implicitHeight: headerSpace + viewRoot.implicitHeight + footer.height

      onMoveRequested: function(dx, dy) {
        if (root.confirmOpen) {
          root.confirmIndex = root.confirmIndex === 0 ? 1 : 0
          return
        }
        if (dx < 0) root.back()
        else if (dx > 0) {
          if (root.cursorItem && typeof root.cursorItem.drill === "function") root.cursorItem.drill()
          else if (root.cursorItem && root.cursorItem.drillable === true) root.activateCursor()
        }
        else root.moveCursor(dy)
      }
      onActivateRequested: {
        if (!root.confirmOpen) root.activateCursor()
        else if (root.confirmIndex === 1) root.runConfirm()
        else root.cancelConfirm()
      }
      onCloseRequested: {
        if (root.confirmOpen) root.cancelConfirm()
        else if (!root.back()) root.close()
      }
      onTabRequested: function(direction) {
        if (root.confirmOpen) root.confirmIndex = root.confirmIndex === 0 ? 1 : 0
        else root.switchPanel(direction)
      }
      onTextKey: function(text) {
        if (root.confirmOpen) return
        if (text === "r" || text === "R") Dashboard.fetch()
      }

      Loader {
        id: header
        width: parent.width
        sourceComponent: root.view === "home" ? homeHeader : pageHeader
      }

      Rectangle {
        id: searchBox
        visible: root.view === "dotfiles"
        width: parent.width
        y: header.height + (visible ? Style.space(10) : 0)
        height: visible ? Style.space(32) : 0
        radius: Style.space(4)
        readonly property color outline: search.activeFocus ? root.accent : root.foreground
        color: Qt.rgba(root.foreground.r, root.foreground.g, root.foreground.b, 0.04)
        border.color: Qt.rgba(outline.r, outline.g, outline.b, 0.45)

        TextInput {
          id: search
          anchors.left: parent.left
          anchors.leftMargin: Style.space(10)
          anchors.right: clearSearch.left
          anchors.verticalCenter: parent.verticalCenter
          font.family: root.fontFamily
          font.pixelSize: Style.font.body
          color: root.foreground
          selectionColor: root.accent
          selectedTextColor: Commons.Color.popups.background
          clip: true
          selectByMouse: true
          text: root.dotQuery
          onTextEdited: {
            root.dotQuery = text
            root.resetDotList()
          }
          Keys.onPressed: function(event) {
            if (event.key === Qt.Key_Escape && root.dotApp)
              root.closeFolder()
            else if (event.key === Qt.Key_Escape && text) {
              root.dotQuery = ""
              root.resetDotList()
            } else if (event.key === Qt.Key_Down || event.key === Qt.Key_Up)
              root.moveCursor(event.key === Qt.Key_Down ? 1 : -1)
            else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter) {
              if (!root.cursorItem) root.moveCursor(1)
              root.activateCursor()
            } else if (event.key === Qt.Key_Right && root.cursorItem && root.cursorActive && cursorPosition === length) {
              if (root.cursorItem.drill) root.cursorItem.drill()
              else root.activateCursor()
            } else return
            event.accepted = true
          }
          Text {
            visible: !search.text && !search.preeditText
            textFormat: Text.PlainText
            text: strings.t("dots.filter")
            font: search.font
            color: root.dim
          }
        }
        PanelActionButton {
          id: clearSearch
          anchors.right: parent.right
          anchors.verticalCenter: parent.verticalCenter
          visible: root.dotQuery !== ""
          iconText: "󰅖"
          foreground: root.foreground
          fontFamily: root.fontFamily
          onClicked: {
            root.dotQuery = ""
            root.resetDotList()
            search.forceActiveFocus()
          }
        }
      }

      Flickable {
        id: panelFlick
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.top: parent.top
        anchors.topMargin: keyCatcher.headerSpace
        anchors.bottom: footer.top
        contentWidth: width
        contentHeight: viewRoot.implicitHeight
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        flickableDirection: Flickable.VerticalFlick
        interactive: contentHeight > height
        ScrollBar.vertical: ScrollBar {
          id: scrollBar
          policy: panelFlick.interactive ? ScrollBar.AlwaysOn : ScrollBar.AlwaysOff
          interactive: true
        }

        Column {
          id: viewRoot
          width: panelFlick.width - (panelFlick.interactive ? scrollBar.width : 0)

          Loader { width: parent.width; active: root.view === "home"; visible: active; sourceComponent: homeView }
          Loader {
            width: parent.width
            active: ["incoming", "outgoing", "other", "local", "conflicts", "checkpoint"].indexOf(root.view) >= 0
            visible: active
            sourceComponent: reviewView
          }
          Loader { width: parent.width; active: root.view === "dotfiles"; visible: active; sourceComponent: dotfilesView }
          Loader { width: parent.width; active: root.view === "history" || root.view === "pathHistory"; visible: active; sourceComponent: historyView }
          Loader { width: parent.width; active: root.view === "bootstrap"; visible: active; sourceComponent: bootstrapView }
          Loader { width: parent.width; active: root.view === "configs"; visible: active; sourceComponent: configsView }
        }
      }

      MouseArea {
        anchors.fill: panelFlick
        anchors.rightMargin: scrollBar.width
        enabled: panelFlick.interactive && !root.confirmOpen
        acceptedButtons: Qt.NoButton
        scrollGestureEnabled: true
        onWheel: function(event) {
          const step = event.pixelDelta.y * 5 || event.angleDelta.y / 120 * Style.space(96)
          event.accepted = step !== 0
          if (step) panelFlick.contentY = Math.max(0, Math.min(panelFlick.contentHeight - panelFlick.height,
            panelFlick.contentY - step))
        }
      }

      Rectangle {
        id: footer
        anchors.bottom: parent.bottom
        width: parent.width
        height: actions.sourceComponent ? actions.height + Style.space(12) : 0
        color: Commons.Color.popups.background
        clip: true

        Loader {
          id: actions
          anchors.bottom: parent.bottom
          width: parent.width
          sourceComponent: {
            if (root.view === "bootstrap") return bootstrapFooter
            if (["incoming", "outgoing", "conflicts"].includes(root.view)
                && !Dashboard.reviewing && root.review !== null && root.reviewTotals.files > 0)
              return reviewFooter
            return null
          }
        }
      }

      ConfirmDialog {
        id: confirm
        anchors.fill: parent
        z: 10
        opened: root.confirmOpen
        selectedIndex: root.confirmIndex
        onSelectedIndexChanged: root.confirmIndex = selectedIndex
        message: root.confirmMessage
        confirmText: root.confirmLabel
        foreground: root.foreground
        fontFamily: root.fontFamily
        onCanceled: root.cancelConfirm()
        onConfirmed: root.runConfirm()
      }
    }
  }

  // Views ------------------------------------------------------------------------

  Component {
    id: pageHeader
    ViewHeader {
      title: root.viewHeading[0]
      caption: root.viewHeading[1]
    }
  }

  Component {
    id: homeHeader
    PanelHero {
      title: root.hero.title
      meta: root.heroMeta
      foreground: root.foreground
      fontFamily: root.fontFamily
      iconComponent: Component {
        Text {
          textFormat: Text.PlainText
          text: root.hero.icon
          color: root.hero.color
          font.family: root.fontFamily
          font.pixelSize: Style.font.display
        }
      }
      trailingControl: Component {
        Row {
          spacing: Style.space(2)

          ActionButton {
            iconText: "󰉋"
            cursorTarget: false
            bordered: false
            tooltipText: strings.t("hero.configTooltip")
            onClicked: root.openInEditor("~/.config/mise")
          }
          ActionButton {
            iconText: "󰑐"
            iconSpinning: Dashboard.fetching
            cursorTarget: false
            bordered: false
            tooltipText: strings.t("hero.checkTooltip")
            onClicked: Dashboard.fetch()
          }
        }
      }
    }
  }

  Component {
    id: homeView

    Column {
      spacing: Style.space(12)

      ResultBanner { visible: root.actionInfo !== null }

      Repeater {
        model: Dashboard.problems
        Notice {
          required property string modelData
          icon: "󰀨"
          tint: root.urgent
          textColor: root.urgent
          text: modelData
        }
      }

      PanelSeparator { visible: root.hasChanges; foreground: root.foreground }

      Section {
        visible: root.hasChanges
        title: strings.t("section.changes")

        NavRow {
          visible: Dashboard.conflictCount > 0
          icon: "󰀦"
          iconColor: root.urgent
          title: root.count("row.conflicts", Dashboard.conflictCount)
          caption: root.pathsCaption(root.changes.conflicts)
          onTriggered: root.go("conflicts")
        }
        NavRow {
          visible: Dashboard.incomingCount > 0
          icon: "󰅢"
          iconColor: root.accent
          title: root.count("row.incoming", Dashboard.incomingCount)
          caption: root.pathsCaption(root.changes.incoming)
          onTriggered: root.go("incoming")
        }
        NavRow {
          visible: Dashboard.bootstrapPending > 0 || Dashboard.declarationsChanged
          icon: "󰏗"
          iconColor: Dashboard.bootstrapPending > 0 ? root.accent : root.foreground
          title: Dashboard.bootstrapPending > 0 ? root.count("row.bootstrap", Dashboard.bootstrapPending) : strings.t("row.declarations")
          caption: root.settingDrift.length ? root.pathsCaption(root.settingDrift.map(function(item) { return item.name }))
            : Dashboard.bootstrapPending > 0 ? strings.t("row.bootstrapCaption") : strings.t("row.declarationsCaption")
          onTriggered: root.go("bootstrap")
        }
        NavRow {
          visible: Dashboard.outgoingCount > 0
          icon: "󰅧"
          title: root.count("row.outgoing", Dashboard.outgoingCount)
          caption: root.pathsCaption(root.changes.outgoing)
          onTriggered: root.go("outgoing")
        }
        NavRow {
          visible: Dashboard.unsavedCount > 0
          icon: "󰏫"
          title: root.count("row.unsaved", Dashboard.unsavedCount)
          caption: strings.t("row.unsavedCaption")
          onTriggered: root.go("local")
        }
        NavRow {
          visible: Dashboard.otherCount > 0
          icon: "󰌢"
          iconColor: root.dim
          title: root.count("row.other", Dashboard.otherCount)
          caption: root.pathsCaption(root.changes.other)
          onTriggered: root.go("other")
        }
      }

      PanelSeparator { foreground: root.foreground }

      Section {
        title: strings.t("section.sync")
        spacing: Style.space(6)

        Column {
          width: parent.width
          leftPadding: Style.space(10)
          rightPadding: Style.space(10)
          spacing: Style.space(5)

          InfoPair { label: strings.t("sync.origin"); value: root.shortOrigin(root.sync.origin) }
          InfoPair { label: strings.t("sync.branch"); value: root.sync.branch || strings.t("none") }
          InfoPair {
            label: strings.t("sync.mode")
            value: root.sync.mode !== "manual" && root.snapshot && root.snapshot.fetch_interval
              ? strings.t("mode." + root.sync.mode + "Every").arg(root.snapshot.fetch_interval)
              : root.modeLabel(root.sync.mode)
          }
          InfoPair { label: strings.t("sync.pulled"); value: root.relTime(root.sync.last_apply) }
          InfoPair { label: strings.t("sync.published"); value: root.relTime(root.sync.last_publish) }
          InfoPair {
            label: strings.t("sync.capture")
            value: root.history.watcher === "running" ? strings.t("capture.running") : strings.t("capture.stopped")
            valueColor: root.history.watcher === "running" ? root.foreground : root.urgent
          }
        }
      }

      PanelSeparator { foreground: root.foreground }

      Section {
        title: strings.t("section.browse")

        NavRow {
          icon: "󰈙"
          title: strings.t("browse.dotfiles")
          caption: root.snapshot ? root.count("browse.dotfilesCount", root.snapshot.dotfiles.length) + " · " + root.dotfileSummary : ""
          onTriggered: root.go("dotfiles")
        }
        NavRow {
          icon: "󰏗"
          title: strings.t("browse.bootstrap")
          caption: Dashboard.resources.length === 0 ? strings.t("browse.nothingDeclared")
            : Dashboard.bootstrapPending > 0 ? root.count("browse.pending", Dashboard.bootstrapPending)
            : root.count("browse.matching", root.resourcesMatching)
              + (root.resourcesOnDemand > 0 ? " · " + root.count("browse.onDemand", root.resourcesOnDemand) : "")
          onTriggered: root.go("bootstrap")
        }
        NavRow {
          icon: "󰋚"
          title: strings.t("browse.history")
          caption: root.history.checkpoints
            ? root.count("browse.checkpoints", root.history.checkpoints) + " · " + strings.t("browse.latest").arg(root.relTime(root.history.latest ? root.history.latest.created_at : null))
            : ""
          onTriggered: root.go("history")
        }
        NavRow {
          icon: "󰒓"
          title: strings.t("browse.config")
          caption: root.snapshot ? root.count("browse.configFiles", root.snapshot.configs.length) + " · " + root.profileLabel : ""
          onTriggered: root.go("configs")
        }
      }
    }
  }

  Component {
    id: reviewView

    Column {
      spacing: Style.space(12)

      LoadingRow { visible: Dashboard.reviewing }

      Notice {
        visible: Dashboard.reviewError !== ""
        icon: "󰀨"
        tint: root.urgent
        textColor: root.urgent
        text: Dashboard.reviewError
      }

      Item {
        visible: !Dashboard.reviewing && root.review !== null
        width: parent.width
        implicitHeight: summaryText.implicitHeight

        Text {
          id: summaryText
          textFormat: Text.PlainText
          width: parent.width - legend.implicitWidth - Style.space(8)
          text: root.reviewTotals.files === 0 ? strings.t("review.empty")
            : root.count("review.files", root.reviewTotals.files)
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
          elide: Text.ElideRight
        }

        Row {
          id: legend
          visible: root.reviewTotals.files > 0
          anchors.right: parent.right
          spacing: Style.space(8)

          Text {
            textFormat: Text.PlainText
            visible: root.view === "conflicts" || root.reviewTotals.additions > 0
            text: root.view === "conflicts" ? strings.t("legend.remote") : "+" + root.n(root.reviewTotals.additions)
            color: root.accent
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
          }
          Text {
            textFormat: Text.PlainText
            visible: root.view === "conflicts" || root.reviewTotals.deletions > 0
            text: root.view === "conflicts" ? strings.t("legend.local") : "−" + root.n(root.reviewTotals.deletions)
            color: root.urgent
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
          }
        }
      }

      Repeater {
        model: root.review && root.review.notes ? root.review.notes : []
        Notice {
          required property string modelData
          icon: "󰋽"
          tint: root.dim
          textColor: root.dim
          text: modelData
        }
      }

      Column {
        width: parent.width
        spacing: Style.space(6)

        Repeater {
          model: root.reviewFiles
          FileRow {
            required property var modelData
            file: modelData
            conflict: root.view === "conflicts"
          }
        }
      }

      Text {
        textFormat: Text.PlainText
        visible: root.review !== null && (root.review.hidden || 0) > 0
        width: parent.width
        text: root.count("review.hidden", root.review ? root.review.hidden || 0 : 0)
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
      }
    }
  }

  Component {
    id: reviewFooter

    Column {
      spacing: Style.space(8)

      PanelSeparator { foreground: root.foreground }

      Notice {
        visible: root.view === "incoming" && Dashboard.conflictCount > 0
        icon: "󰀦"
        tint: root.urgent
        text: root.count("hold.conflicts", Dashboard.conflictCount)
      }
      Notice {
        visible: root.view === "outgoing" && Dashboard.incomingCount > 0
        icon: "󰋽"
        tint: root.foreground
        text: strings.t("hold.pullFirst")
      }
      Notice {
        visible: root.view === "conflicts"
        icon: "󰋽"
        tint: root.foreground
        text: root.otherPullCount > 0 ? root.count("hold.resolveAlsoPulls", root.otherPullCount) : strings.t("hold.choose")
      }
      Notice {
        visible: root.view === "incoming" && Dashboard.conflictCount === 0
        icon: "󰕌"
        tint: root.dim
        textColor: root.dim
        text: strings.t(root.pullHeld ? "hold.paused" : root.writeCount ? "hold.undoable" : "hold.noWrites")
      }

      Row {
        anchors.right: parent.right
        spacing: Style.space(8)

        ActionButton {
          visible: root.view === "incoming" && Dashboard.conflictCount > 0
          text: strings.t("action.reviewConflicts")
          onClicked: root.go("conflicts")
        }
        ActionButton {
          visible: root.view === "outgoing" && Dashboard.incomingCount > 0
          text: strings.t("action.reviewIncoming")
          onClicked: root.go("incoming")
        }
        ActionButton {
          visible: root.view === "incoming"
          primary: true
          enabled: Dashboard.conflictCount === 0 && !root.pullHeld && root.writeCount > 0 && Dashboard.acting === ""
          iconText: "󰅢"
          text: root.count("action.pullCount", root.writeCount)
          onClicked: root.pull()
        }
        ActionButton {
          visible: root.view === "outgoing"
          primary: true
          enabled: Dashboard.incomingCount === 0 && Dashboard.acting === ""
          iconText: "󰅧"
          text: strings.t("action.publish")
          onClicked: root.publish()
        }
        ActionButton {
          visible: root.view === "conflicts"
          primary: true
          enabled: root.allChosen && Dashboard.acting === ""
          text: strings.t("action.resolve")
          onClicked: root.resolve()
        }
      }
    }
  }

  component FolderTile: CursorSurface {
    id: tile
    required property var app
    readonly property string groupKey: app.name
    property bool cursorTarget: true
    function activate() {
      if (current) root.closeFolder()
      else root.selectFolder(app, false)
    }
    function drill() { activate() }
    height: Style.space(48)
    current: root.dotApp === groupKey
    bordered: true
    hasCursor: root.cursorActive && root.cursorItem === tile

    Text {
      id: glyph
      textFormat: Text.PlainText
      text: tile.current ? "󰝰" : "󰉋"
      x: Style.space(10)
      anchors.verticalCenter: parent.verticalCenter
      color: root.accent
      font.family: root.fontFamily
      font.pixelSize: Style.font.icon
    }
    Text {
      id: badge
      anchors.right: parent.right
      anchors.rightMargin: Style.space(10)
      anchors.verticalCenter: parent.verticalCenter
      textFormat: Text.PlainText
      text: root.n(tile.app.files.length)
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
    }
    Text {
      anchors.left: glyph.right
      anchors.leftMargin: Style.space(9)
      anchors.right: badge.left
      anchors.rightMargin: Style.space(3)
      anchors.verticalCenter: parent.verticalCenter
      textFormat: Text.PlainText
      text: tile.groupKey
      color: root.foreground
      font.family: root.fontFamily
      font.pixelSize: Style.font.body
      elide: Text.ElideRight
    }
    MouseArea {
      anchors.fill: parent
      acceptedButtons: Qt.LeftButton | Qt.RightButton
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onEntered: root.setCursor(tile)
      onClicked: function(mouse) {
        if (mouse.button === Qt.RightButton) root.editFolder(tile.app)
        else tile.activate()
      }
    }
  }

  component FolderFiles: Column {
    Repeater {
      model: root.dotCurrent ? root.dotCurrent.files : []
      PathRow {
        required property var modelData
        required property int index
        readonly property var record: modelData.item
        readonly property bool attention: !["tracked", "applied", "absent"].includes(record.state)
        path: record.name
        displayName: modelData.name
        leadingIcon: record.directory ? "󰉋" : "󰈔"
        detail: record.unsaved ? strings.t("state.unsaved") : attention ? record.state
          : record.files > 1 ? root.count("dotfiles.files", record.files)
          : root.dotfileGroups.length > 1 ? root.scopeLabel(record.scope) : ""
        detailColor: attention ? root.urgent : record.unsaved ? root.accent : root.dim
        onTriggered: root.openInEditor(path)
        onHistoryRequested: root.go("pathHistory", path)

        PanelSeparator {
          visible: index > 0
          anchors.top: parent.top
          anchors.left: parent.left
          anchors.right: parent.right
          anchors.leftMargin: Style.space(10)
          anchors.rightMargin: Style.space(10)
          foreground: root.foreground
          strength: 0.09
        }
      }
    }
  }

  Component {
    id: dotfilesView
    Column {
      spacing: Style.space(12)
      LoadingRow { visible: !root.snapshot }
      PanelSectionHeader {
        visible: !!root.snapshot && root.dotSections.length === 0
        text: strings.t("dots.empty")
        foreground: root.foreground
        fontFamily: root.fontFamily
      }
      NavRow {
        visible: root.choosingFolder
        icon: "󰁍"
        title: strings.t("dots.folders")
        caption: strings.t("dots.back")
        titleColor: root.accent
        drillable: false
        onTriggered: root.closeFolder()
      }
      Repeater {
        model: root.choosingFolder && root.dotCurrent ? root.dotCurrent.folders : []
        NavRow {
          required property string modelData
          icon: "󰉋"
          title: modelData
          onTriggered: root.openInEditor(modelData)
        }
      }
      Repeater {
        model: root.choosingFolder ? [] : root.dotSections
        Column {
          id: section
          required property var modelData
          width: parent.width
          spacing: Style.space(6)
          PanelSectionHeader {
            text: strings.t("dots." + section.modelData.id) + " · " + root.n(section.modelData.count)
            color: root.accent
            fontFamily: root.fontFamily
          }
          Repeater {
            model: section.modelData.rows
            Column {
              id: band
              required property var modelData
              readonly property bool selected: modelData.some(app => app.name === root.dotApp)
              width: section.width
              spacing: Style.space(4)
              Row {
                id: tiles
                width: band.width
                spacing: Style.space(6)
                Repeater {
                  model: band.modelData
                  FolderTile {
                    required property var modelData
                    app: modelData
                    width: Math.floor((tiles.width - tiles.spacing) / 2)
                  }
                }
              }
              Loader {
                width: band.width
                active: band.selected
                visible: active
                sourceComponent: Rectangle {
                  color: Qt.rgba(root.accent.r, root.accent.g, root.accent.b, 0.06)
                  radius: Style.cornerRadius
                  implicitHeight: entries.implicitHeight + Style.space(12)
                  FolderFiles {
                    id: entries
                    anchors.centerIn: parent
                    width: parent.width - Style.space(12)
                  }
                }
              }
            }
          }
        }
      }
    }
  }

  Component {
    id: historyView

    Column {
      spacing: Style.space(12)

      LoadingRow { visible: root.view === "pathHistory" && Dashboard.reviewing }

      Text {
        textFormat: Text.PlainText
        visible: !Dashboard.reviewing && root.visibleCheckpoints.length === 0
        width: parent.width
        text: strings.t("history.empty")
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.body
        horizontalAlignment: Text.AlignHCenter
      }

      Column {
        width: parent.width
        spacing: Style.space(4)

        Repeater {
          model: root.visibleCheckpoints
          NavRow {
            required property var modelData
            icon: root.triggerIcon(modelData.trigger)
            iconColor: modelData.trigger === "apply" && !modelData.empty ? root.accent : root.dim
            titleColor: modelData.empty ? root.dim : root.foreground
            trailing: modelData.empty ? strings.t("history.noChanges") : ""
            title: modelData.operation === "apply" && modelData.affected > 0 ? root.count("history.pulled", modelData.affected)
              : modelData.description || root.triggerLabel(modelData.trigger)
            caption: "#" + modelData.id + " · " + root.triggerLabel(modelData.trigger) + " · " + root.relTime(modelData.created_at)
              + (modelData.affected > 0 ? " · " + root.count("dotfiles.files", modelData.affected) : "")
            onTriggered: root.go("checkpoint", modelData.id + (root.view === "pathHistory" ? " " + root.viewArg : ""))
          }
        }
      }
    }
  }

  Component {
    id: bootstrapView

    Column {
      spacing: Style.space(14)

      ResultBanner {
        visible: !!Dashboard.recentAction && Dashboard.recentAction.action === "bootstrap"
      }

      Row {
        width: parent.width
        spacing: Style.space(12)

        Text {
          id: bootstrapGlyph
          textFormat: Text.PlainText
          anchors.verticalCenter: parent.verticalCenter
          text: root.previewHasChanges ? "󰏗" : root.preview ? "󰗠" : "󰑐"
          color: root.previewHasChanges ? root.accent : root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.display
        }

        Column {
          anchors.verticalCenter: parent.verticalCenter
          width: parent.width - bootstrapGlyph.width - parent.spacing
          spacing: Style.space(2)

          Text {
            textFormat: Text.PlainText
            width: parent.width
            text: root.previewTitle
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Style.font.title
            font.bold: true
            wrapMode: Text.Wrap
          }
          Row {
            width: parent.width
            spacing: Style.space(6)

            Text {
              id: checkingSpinner
              textFormat: Text.PlainText
              visible: Dashboard.previewing
              text: "󰑐"
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              RotationAnimation on rotation {
                from: 0; to: 360; loops: Animation.Infinite
                duration: Style.duration(900)
                running: checkingSpinner.visible && !Style.reduceMotion
              }
            }
            Text {
              textFormat: Text.PlainText
              width: parent.width - (checkingSpinner.visible ? checkingSpinner.width + parent.spacing : 0)
              text: root.previewCaption
              visible: text !== ""
              color: root.dim
              font.family: root.fontFamily
              font.pixelSize: Style.font.caption
              wrapMode: Text.Wrap
            }
          }
        }
      }

      Row {
        visible: root.preview !== null
        width: parent.width
        spacing: Style.space(8)

        StatChip {
          width: (parent.width - parent.spacing * 2) / 3
          icon: "󰐕"; value: root.previewChangeCount; label: strings.t("bootstrap.statChange")
          tint: root.previewChangeCount > 0 ? root.accent : root.dim
        }
        StatChip {
          width: (parent.width - parent.spacing * 2) / 3
          icon: "󰑐"; value: root.previewRuns.length; label: strings.t("bootstrap.statRuns")
          tint: root.previewRuns.length > 0 ? root.foreground : root.dim
        }
        StatChip {
          width: (parent.width - parent.spacing * 2) / 3
          icon: "󰄬"; value: root.previewSame.length; label: strings.t("bootstrap.statSame")
          tint: root.dim
        }
      }

      Notice {
        visible: Dashboard.previewError !== ""
        icon: "󰀨"
        tint: root.urgent
        textColor: root.urgent
        text: Dashboard.previewError
      }

      Notice {
        visible: Dashboard.declarationsChanged && !root.previewHasChanges
        icon: "󰋽"
        tint: root.dim
        textColor: root.dim
        text: strings.t("bootstrap.declarations")
      }

      Section {
        visible: root.settingDrift.length > 0 && !root.showAllResources
        title: strings.t("kind.setting")
        Repeater {
          model: root.settingDrift
          ResourceRow { required property var modelData; resource: modelData }
        }
      }

      Section {
        visible: root.previewChanges.length > 0
        title: strings.t("bootstrap.willChange")
        spacing: Style.space(8)

        Repeater {
          model: root.previewChanges
          PreviewStage { required property var modelData; stage: modelData }
        }
      }

      Section {
        visible: root.previewRuns.length > 0
        title: strings.t("bootstrap.runsSection")
        spacing: Style.space(8)

        Text {
          textFormat: Text.PlainText
          width: parent.width
          text: strings.t("bootstrap.runsCaption")
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          wrapMode: Text.Wrap
        }

        Repeater {
          model: root.previewRuns
          PreviewStage { required property var modelData; stage: modelData }
        }
      }

      Section {
        visible: root.previewSame.length > 0
        title: strings.t("bootstrap.unchanged")
        spacing: Style.space(2)

        Repeater {
          model: root.previewSame
          SameRow { required property var modelData; stage: modelData }
        }
      }

      Section {
        visible: root.previewWarnings.length > 0
        title: strings.t("bootstrap.warnings")

        Repeater {
          model: root.previewWarnings
          Notice { required property var modelData; icon: "󰀦"; tint: root.urgent; textColor: root.dim; text: modelData }
        }
      }

      ToggleRow {
        title: strings.t("bootstrap.showAll")
        caption: strings.t("bootstrap.showAllCaption")
        checked: root.showAllResources
        onToggled: root.showAllResources = !root.showAllResources
      }

      Repeater {
        model: root.showAllResources ? root.resourceGroups : []

        Section {
          required property var modelData
          title: root.kindLabel(modelData.kind) + " · " + root.n(modelData.total)
          spacing: Style.space(2)

          Repeater {
            model: modelData.items
            ResourceRow { required property var modelData; resource: modelData }
          }
        }
      }
    }
  }

  Component {
    id: bootstrapFooter

    Column {
      spacing: Style.space(14)

      PanelSeparator { foreground: root.foreground }

      Notice {
        icon: "󰋽"
        tint: root.dim
        textColor: root.dim
        text: strings.t("run.authNote")
      }

      Row {
        anchors.right: parent.right
        spacing: Style.space(8)

        ActionButton {
          iconText: "󰑐"
          text: strings.t("action.checkAgain")
          enabled: !Dashboard.previewing && Dashboard.acting === ""
          onClicked: Dashboard.runPreview(true)
        }
        ActionButton {
          primary: true
          iconText: "󰄬"
          enabled: !Dashboard.busy && !Dashboard.previewing && !Dashboard.previewStale
            && !Dashboard.previewError && Dashboard.acting === ""
          text: strings.t("action.applyBootstrap")
          onClicked: root.runBootstrap()
        }
      }
    }
  }

  Component {
    id: configsView

    Column {
      spacing: Style.space(12)

      Column {
        width: parent.width
        spacing: Style.space(4)

        Repeater {
          model: root.snapshot ? root.snapshot.configs : []

          CursorSurface {
            required property var modelData
            width: parent.width
            implicitHeight: configLayout.implicitHeight + Style.spacing.rowPaddingX
            foreground: root.foreground

            RowLayout {
              id: configLayout
              anchors.left: parent.left
              anchors.right: parent.right
              anchors.verticalCenter: parent.verticalCenter
              anchors.leftMargin: Style.space(10)
              anchors.rightMargin: Style.space(10)
              spacing: Style.space(10)

              ColumnLayout {
                Layout.fillWidth: true
                spacing: Style.space(1)

                Text {
                  textFormat: Text.PlainText
                  Layout.fillWidth: true
                  text: modelData.name
                  color: root.foreground
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.body
                  elide: Text.ElideMiddle
                }
                Text {
                  textFormat: Text.PlainText
                  Layout.fillWidth: true
                  text: {
                    var counts = modelData.counts || {}
                    var parts = Object.keys(counts).map(function(kind) { return root.count("config.count." + kind, counts[kind]) })
                    return parts.length > 0 ? parts.join(" · ") : strings.t("config.settingsOnly")
                  }
                  color: root.dim
                  font.family: root.fontFamily
                  font.pixelSize: Style.font.caption
                  wrapMode: Text.Wrap
                }
              }

              ScopeTag { scope: modelData.scope; Layout.alignment: Qt.AlignVCenter }
            }
          }
        }
      }
    }
  }

  // Building blocks --------------------------------------------------------------

  component Section: Column {
    property string title: ""
    width: parent ? parent.width : 0
    spacing: Style.space(4)

    PanelSectionHeader {
      text: parent.title
      foreground: root.foreground
      fontFamily: root.fontFamily
      bottomPadding: Style.space(4)
    }
  }

  component ViewHeader: Item {
    id: viewHeader
    property string title: ""
    property string caption: ""
    width: parent ? parent.width : 0
    implicitHeight: Math.max(backButton.implicitHeight, headerText.implicitHeight)

    ActionButton {
      id: backButton
      anchors.left: parent.left
      anchors.verticalCenter: parent.verticalCenter
      cursorTarget: false
      bordered: false
      iconText: "󰁍"
      tooltipText: strings.t("back")
      onClicked: root.back()
    }

    Column {
      id: headerText
      anchors.left: backButton.right
      anchors.leftMargin: Style.space(8)
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(1)

      Text {
        textFormat: Text.PlainText
        width: parent.width
        text: viewHeader.title
        color: root.foreground
        font.family: root.fontFamily
        font.pixelSize: Style.font.title
        font.bold: true
        elide: Text.ElideRight
      }
      Text {
        textFormat: Text.PlainText
        visible: text !== ""
        width: parent.width
        text: viewHeader.caption
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        elide: Text.ElideMiddle
      }
    }
  }

  component ActionButton: Button {
    id: actionButton
    property bool primary: false
    property bool cursorTarget: visible && enabled
    property bool drillable: false
    function activate() { actionButton.clicked() }

    hasCursor: root.cursorActive && root.cursorItem === actionButton
    bordered: true
    selected: primary
    foreground: root.foreground
    fontFamily: root.fontFamily
    opacity: enabled ? 1 : 0.4
    onHovered: function(isHovered) { if (isHovered && actionButton.enabled && actionButton.cursorTarget) root.setCursor(actionButton) }
  }

  component NavRow: CursorSurface {
    id: navRow
    property string icon: ""
    property color iconColor: root.foreground
    property string title: ""
    property string caption: ""
    property color titleColor: root.foreground
    property string trailing: ""
    property color trailingColor: root.dim
    property bool drillable: true
    property bool cursorTarget: true
    signal triggered()
    function activate() { navRow.triggered() }

    hasCursor: root.cursorActive && root.cursorItem === navRow
    foreground: root.foreground
    width: parent ? parent.width : 0
    implicitHeight: navLayout.implicitHeight + Style.spacing.rowPaddingX

    MouseArea {
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onEntered: root.setCursor(navRow)
      onClicked: navRow.activate()
    }

    RowLayout {
      id: navLayout
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      anchors.leftMargin: Style.space(10)
      anchors.rightMargin: Style.space(8)
      spacing: Style.space(10)

      Text {
        textFormat: Text.PlainText
        text: navRow.icon
        color: navRow.iconColor
        font.family: root.fontFamily
        font.pixelSize: Style.font.icon
        horizontalAlignment: Text.AlignHCenter
        Layout.preferredWidth: Style.space(18)
        Layout.alignment: Qt.AlignVCenter
      }

      ColumnLayout {
        Layout.fillWidth: true
        spacing: Style.space(1)

        Text {
          textFormat: Text.PlainText
          Layout.fillWidth: true
          text: navRow.title
          color: navRow.titleColor
          font.family: root.fontFamily
          font.pixelSize: Style.font.body
          elide: Text.ElideRight
        }
        Text {
          textFormat: Text.PlainText
          Layout.fillWidth: true
          visible: navRow.caption !== ""
          text: navRow.caption
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
        }
      }

      Text {
        textFormat: Text.PlainText
        visible: navRow.trailing !== ""
        text: navRow.trailing
        color: navRow.trailingColor
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        Layout.alignment: Qt.AlignVCenter
      }

      Text {
        textFormat: Text.PlainText
        visible: navRow.drillable
        text: "󰅂"
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        Layout.alignment: Qt.AlignVCenter
      }
    }
  }

  component PathRow: CursorSurface {
    id: pathRow
    property string path: ""
    property string displayName: ""
    property string leadingIcon: ""
    property string detail: ""
    property color detailColor: root.dim
    property bool cursorTarget: true
    property bool drillable: false
    signal triggered()
    signal historyRequested()
    function activate() { pathRow.triggered() }
    function drill() { pathRow.historyRequested() }

    hasCursor: root.cursorActive && root.cursorItem === pathRow
    foreground: root.foreground
    width: parent ? parent.width : 0
    implicitHeight: nameText.implicitHeight + Style.space(12)

    MouseArea {
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onEntered: root.setCursor(pathRow)
      onClicked: pathRow.activate()
    }

    Text {
      id: fileIcon
      x: Style.space(10)
      anchors.verticalCenter: parent.verticalCenter
      textFormat: Text.PlainText
      text: pathRow.leadingIcon
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
      width: Style.space(22)
    }

    Text {
      id: nameText
      textFormat: Text.PlainText
      anchors.left: fileIcon.right
      anchors.verticalCenter: parent.verticalCenter
      width: Math.min(implicitWidth, Math.max(0, detailText.x - x - Style.space(12)))
      text: pathRow.displayName
      color: root.foreground
      font.family: root.fontFamily
      font.pixelSize: Style.font.body
      elide: Text.ElideRight
    }

    Text {
      id: detailText
      textFormat: Text.PlainText
      anchors.right: rowActions.left
      anchors.rightMargin: Style.space(8)
      anchors.verticalCenter: parent.verticalCenter
      text: pathRow.detail
      color: pathRow.detailColor
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
    }

    // Shown on the highlighted row only; the space stays reserved so names do not shift.
    Row {
      id: rowActions
      anchors.right: parent.right
      anchors.rightMargin: Style.space(4)
      anchors.verticalCenter: parent.verticalCenter
      spacing: Style.space(2)
      opacity: pathRow.hasCursor ? 1 : 0
      enabled: pathRow.hasCursor

      PanelActionButton {
        iconText: "󰏫"
        tooltipText: strings.t("dotfiles.open")
        foreground: root.foreground
        fontFamily: root.fontFamily
        fontSize: Style.font.bodySmall
        onClicked: pathRow.activate()
        onHovered: function(isHovered) { if (isHovered) root.setCursor(pathRow) }
      }
      PanelActionButton {
        iconText: "󰋚"
        tooltipText: strings.t("dotfiles.history")
        foreground: root.foreground
        fontFamily: root.fontFamily
        fontSize: Style.font.bodySmall
        onClicked: pathRow.drill()
        onHovered: function(isHovered) { if (isHovered) root.setCursor(pathRow) }
      }
    }
  }

  component ToggleRow: CursorSurface {
    id: toggleRow
    property string title: ""
    property string caption: ""
    property bool checked: false
    property bool cursorTarget: true
    property bool drillable: false
    signal toggled()
    function activate() { toggleRow.toggled() }

    hasCursor: root.cursorActive && root.cursorItem === toggleRow
    foreground: root.foreground
    width: parent ? parent.width : 0
    implicitHeight: toggleLayout.implicitHeight + Style.spacing.rowPaddingX

    MouseArea {
      anchors.fill: parent
      hoverEnabled: true
      cursorShape: Qt.PointingHandCursor
      onEntered: root.setCursor(toggleRow)
      onClicked: toggleRow.activate()
    }

    RowLayout {
      id: toggleLayout
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      anchors.leftMargin: Style.space(10)
      anchors.rightMargin: Style.space(8)
      spacing: Style.space(10)

      ColumnLayout {
        Layout.fillWidth: true
        spacing: Style.space(1)

        Text {
          textFormat: Text.PlainText
          Layout.fillWidth: true
          text: toggleRow.title
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.body
          elide: Text.ElideRight
        }
        Text {
          textFormat: Text.PlainText
          Layout.fillWidth: true
          text: toggleRow.caption
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          wrapMode: Text.Wrap
        }
      }

      ToggleSwitch {
        checked: toggleRow.checked
        foreground: root.foreground
        cursorRing: false
        Layout.alignment: Qt.AlignVCenter
        onToggled: toggleRow.activate()
        onHovered: function(isHovered) { if (isHovered) root.setCursor(toggleRow) }
      }
    }
  }

  component InfoPair: Item {
    property string label: ""
    property string value: ""
    property color valueColor: root.foreground
    width: parent ? parent.width - parent.leftPadding - parent.rightPadding : 0
    implicitHeight: Math.max(pairLabel.implicitHeight, pairValue.implicitHeight)

    Text {
      id: pairLabel
      textFormat: Text.PlainText
      text: parent.label
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
    }

    Text {
      id: pairValue
      textFormat: Text.PlainText
      anchors.right: parent.right
      width: Math.min(implicitWidth, parent.width - pairLabel.implicitWidth - Style.space(16))
      text: parent.value
      color: parent.valueColor
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
      horizontalAlignment: Text.AlignRight
      elide: Text.ElideMiddle
    }
  }

  component Notice: Item {
    id: notice
    property string icon: "󰋽"
    property color tint: root.foreground
    property color textColor: root.foreground
    property string text: ""
    width: parent ? parent.width : 0
    implicitHeight: Math.max(noticeIcon.implicitHeight, noticeText.implicitHeight)

    Text {
      id: noticeIcon
      textFormat: Text.PlainText
      text: notice.icon
      color: notice.tint
      font.family: root.fontFamily
      font.pixelSize: Style.font.body
    }

    Text {
      id: noticeText
      textFormat: Text.PlainText
      x: Style.space(22)
      width: parent.width - x
      text: notice.text
      color: notice.textColor
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
      wrapMode: Text.Wrap
    }
  }

  component LoadingRow: Row {
    property string text: strings.t("loading")
    spacing: Style.space(8)

    Text {
      id: spinner
      textFormat: Text.PlainText
      text: "󰑐"
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.body
      RotationAnimation on rotation {
        from: 0
        to: 360
        duration: Style.duration(900)
        loops: Animation.Infinite
        running: spinner.visible && !Style.reduceMotion
      }
    }

    Text {
      textFormat: Text.PlainText
      text: parent.text
      color: root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.bodySmall
    }
  }

  component ScopeTag: BorderSurface {
    id: scopeTag
    property string scope: ""
    readonly property bool profile: root.isProfile(scope)
    visible: scope !== ""
    implicitWidth: scopeText.implicitWidth + Style.space(10)
    implicitHeight: scopeText.implicitHeight + Style.space(2)
    color: "transparent"
    radius: Style.cornerRadius
    borderSpec: Border.flat(Util.alpha(profile ? root.accent : root.foreground, 0.35), 1)

    Text {
      id: scopeText
      textFormat: Text.PlainText
      anchors.centerIn: parent
      text: scopeTag.scope
      color: scopeTag.profile ? root.accent : root.dim
      font.family: root.fontFamily
      font.pixelSize: Style.font.caption
    }
  }

  component ResultBanner: BorderSurface {
    id: banner
    readonly property var info: root.actionInfo
    readonly property color tint: !info ? root.foreground : info.running ? root.foreground : info.ok ? root.accent : root.urgent
    width: parent ? parent.width : 0
    implicitHeight: bannerLayout.implicitHeight + Style.space(14)
    color: Util.alpha(tint, 0.08)
    borderSpec: Border.flat(Util.alpha(tint, 0.35), 1)
    radius: Style.cornerRadius

    RowLayout {
      id: bannerLayout
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      anchors.leftMargin: Style.space(10)
      anchors.rightMargin: Style.space(6)
      spacing: Style.space(10)

      Item {
        implicitWidth: Math.max(statusGlyph.implicitWidth, spinnerGlyph.implicitWidth)
        implicitHeight: Math.max(statusGlyph.implicitHeight, spinnerGlyph.implicitHeight)
        Layout.alignment: Qt.AlignVCenter

        Text {
          id: statusGlyph
          textFormat: Text.PlainText
          anchors.centerIn: parent
          visible: !!banner.info && !banner.info.running
          text: !banner.info ? "" : banner.info.ok ? "󰗠" : "󰀨"
          color: banner.tint
          font.family: root.fontFamily
          font.pixelSize: Style.font.icon
        }

        Text {
          id: spinnerGlyph
          textFormat: Text.PlainText
          anchors.centerIn: parent
          visible: !!banner.info && banner.info.running
          text: "󰑐"
          color: banner.tint
          font.family: root.fontFamily
          font.pixelSize: Style.font.icon
          RotationAnimation on rotation {
            from: 0
            to: 360
            duration: Style.duration(900)
            loops: Animation.Infinite
            running: spinnerGlyph.visible && !Style.reduceMotion
          }
        }
      }

      ColumnLayout {
        Layout.fillWidth: true
        spacing: Style.space(1)

        Text {
          textFormat: Text.PlainText
          Layout.fillWidth: true
          text: banner.info ? banner.info.title : ""
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.body
          elide: Text.ElideRight
        }
        Text {
          textFormat: Text.PlainText
          Layout.fillWidth: true
          text: banner.info ? banner.info.caption : ""
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          wrapMode: Text.Wrap
        }
      }

      ActionButton {
        visible: !!banner.info && banner.info.undo !== null
        iconText: "󰕌"
        text: strings.t("action.undo")
        enabled: Dashboard.acting === ""
        Layout.alignment: Qt.AlignVCenter
        onClicked: root.undo(banner.info.undo)
      }

      PanelActionButton {
        visible: !!banner.info && !banner.info.running
        iconText: "󰅖"
        tooltipText: strings.t("dismiss")
        foreground: root.foreground
        fontFamily: root.fontFamily
        Layout.alignment: Qt.AlignVCenter
        onClicked: Dashboard.dismissAction()
      }
    }
  }

  component StatChip: BorderSurface {
    id: statChip
    property string icon: ""
    property int value: 0
    property string label: ""
    property color tint: root.foreground
    implicitHeight: statColumn.implicitHeight + Style.space(14)
    color: Util.alpha(tint, value > 0 && tint !== root.dim ? 0.08 : 0.03)
    borderSpec: Border.flat(Util.alpha(tint, 0.3), 1)
    radius: Style.cornerRadius

    Column {
      id: statColumn
      anchors.verticalCenter: parent.verticalCenter
      x: Style.space(10)
      width: parent.width - Style.space(20)
      spacing: Style.space(1)

      Text {
        textFormat: Text.PlainText
        text: statChip.icon + "  " + root.n(statChip.value)
        color: statChip.value > 0 ? statChip.tint : root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.title
        font.bold: true
      }
      Text {
        textFormat: Text.PlainText
        width: parent.width
        text: statChip.label
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        elide: Text.ElideRight
      }
    }
  }

  // One bootstrap step that will change something or runs every time.
  component PreviewStage: BorderSurface {
    id: previewStage
    property var stage: null
    readonly property bool changing: stage && stage.status === "change"
    readonly property color tint: stage?.removal ? root.urgent : changing ? root.accent : root.foreground
    width: parent ? parent.width : 0
    implicitHeight: stageColumn.implicitHeight + Style.space(16)
    color: Util.alpha(tint, changing ? 0.06 : 0.03)
    borderSpec: Border.flat(Util.alpha(tint, changing ? 0.35 : 0.15), 1)
    radius: Style.cornerRadius

    Column {
      id: stageColumn
      x: Style.space(12)
      y: Style.space(8)
      width: parent.width - Style.space(24)
      spacing: Style.space(6)

      Row {
        width: parent.width
        spacing: Style.space(8)

        Text {
          textFormat: Text.PlainText
          text: previewStage.changing ? "󰏗" : "󰑐"
          color: previewStage.tint
          font.family: root.fontFamily
          font.pixelSize: Style.font.body
        }
        Text {
          textFormat: Text.PlainText
          width: parent.width - Style.space(30)
          text: previewStage.stage ? previewStage.stage.title : ""
          color: root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.body
          font.bold: true
          elide: Text.ElideRight
        }
      }

      Repeater {
        model: previewStage.stage ? previewStage.stage.changes : []

        Row {
          required property var modelData
          width: stageColumn.width
          spacing: Style.space(8)

          Text {
            textFormat: Text.PlainText
            text: previewStage.stage.removal ? "−" : "+"
            color: previewStage.tint
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
            font.bold: true
          }
          Text {
            textFormat: Text.PlainText
            width: parent.width - Style.space(20)
            text: modelData
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Style.font.bodySmall
            wrapMode: Text.WrapAnywhere
          }
        }
      }

      Repeater {
        model: previewStage.stage ? previewStage.stage.notes : []
        Text {
          required property var modelData
          textFormat: Text.PlainText
          width: stageColumn.width
          text: modelData
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          wrapMode: Text.Wrap
        }
      }

      Repeater {
        model: previewStage.stage ? previewStage.stage.commands : []

        Rectangle {
          id: commandBox
          required property var modelData
          readonly property var lines: String(modelData).split("\n")
          readonly property int shown: 6
          width: stageColumn.width
          implicitHeight: commandText.implicitHeight + Style.space(10)
          radius: Style.cornerRadius
          color: Util.alpha(root.foreground, 0.05)

          Text {
            id: commandText
            textFormat: Text.PlainText
            x: Style.space(8)
            y: Style.space(5)
            width: parent.width - Style.space(16)
            text: "$ " + commandBox.lines.slice(0, commandBox.shown).join("\n  ")
              + (commandBox.lines.length > commandBox.shown
                ? "\n  " + root.count("bootstrap.moreLines", commandBox.lines.length - commandBox.shown) : "")
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            wrapMode: Text.WrapAnywhere
          }
        }
      }
    }
  }

  // A step with nothing to do, as one quiet line.
  component SameRow: Item {
    id: sameRow
    property var stage: null
    width: parent ? parent.width : 0
    implicitHeight: sameLayout.implicitHeight + Style.space(6)

    RowLayout {
      id: sameLayout
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      anchors.leftMargin: Style.space(10)
      anchors.rightMargin: Style.space(10)
      spacing: Style.space(10)

      Text {
        textFormat: Text.PlainText
        text: "󰄬"
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        Layout.preferredWidth: Style.space(18)
        horizontalAlignment: Text.AlignHCenter
        Layout.alignment: Qt.AlignTop
      }
      Text {
        textFormat: Text.PlainText
        text: sameRow.stage ? sameRow.stage.title : ""
        color: root.foreground
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        Layout.preferredWidth: Style.space(130)
        Layout.alignment: Qt.AlignTop
        elide: Text.ElideRight
      }
      Text {
        textFormat: Text.PlainText
        Layout.fillWidth: true
        Layout.alignment: Qt.AlignTop
        text: sameRow.stage && sameRow.stage.same.length > 0 ? sameRow.stage.same.join("\n")
          : strings.t("bootstrap.nothing")
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        wrapMode: Text.Wrap
      }
    }
  }

  component ResourceRow: Item {
    id: resourceRow
    property var resource: null
    readonly property string resourceState: resource ? resource.state : ""
    readonly property bool removal: resource?.action === "remove"
    readonly property color tint: removal || resourceState === "unknown" ? root.urgent : resourceState === "pending" ? root.accent : root.dim
    width: parent ? parent.width : 0
    implicitHeight: resourceLayout.implicitHeight + Style.space(8)

    RowLayout {
      id: resourceLayout
      anchors.left: parent.left
      anchors.right: parent.right
      anchors.verticalCenter: parent.verticalCenter
      anchors.leftMargin: Style.space(10)
      anchors.rightMargin: Style.space(10)
      spacing: Style.space(10)

      Text {
        textFormat: Text.PlainText
        text: resourceRow.removal ? "−" : ({ ok: "󰄬", pending: "󰐕", unknown: "󰀦", always: "󰑐", "on-demand": "󰇚" })[resourceRow.resourceState] || "·"
        color: resourceRow.tint
        font.family: root.fontFamily
        font.pixelSize: Style.font.bodySmall
        horizontalAlignment: Text.AlignHCenter
        Layout.preferredWidth: Style.space(18)
        Layout.alignment: Qt.AlignVCenter
      }

      ColumnLayout {
        Layout.fillWidth: true
        spacing: Style.space(1)

        Text {
          textFormat: Text.PlainText
          Layout.fillWidth: true
          text: resourceRow.resource ? resourceRow.resource.name : ""
          color: resourceRow.resourceState === "ok" || resourceRow.resourceState === "on-demand" ? root.dim : root.foreground
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
          elide: Text.ElideMiddle
        }
        Text {
          textFormat: Text.PlainText
          Layout.fillWidth: true
          visible: text !== ""
          text: {
            var item = resourceRow.resource
            if (!item) return ""
            if (item.state === "always") return strings.t("resource.always")
            if (item.state === "on-demand") return strings.t("resource.onDemand")
            if (item.state === "ok") return item.current
            var detail = item.current && item.desired ? strings.t("resource.change").arg(item.current).arg(item.desired)
              : item.current || item.desired
            return item.action + (detail ? " · " + detail : "")
          }
          color: resourceRow.resourceState === "pending" || resourceRow.resourceState === "unknown" ? resourceRow.tint : root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.caption
          elide: Text.ElideRight
        }
      }

      ScopeTag { scope: resourceRow.resource ? resourceRow.resource.scope : ""; Layout.alignment: Qt.AlignVCenter }
    }
  }

  component FileRow: Column {
    id: fileRow
    property var file: null
    property bool conflict: false
    readonly property bool open: !!file && !!root.expanded[file.path]
    readonly property string choice: file ? root.choices[file.path] || "" : ""
    readonly property color statusColor: !file ? root.foreground
      : file.status === "added" ? root.accent : file.status === "deleted" ? root.urgent : root.foreground
    width: parent ? parent.width : 0
    spacing: Style.space(4)

    CursorSurface {
      id: fileHeader
      property bool cursorTarget: true
      property bool drillable: false
      function activate() { if (fileRow.file) root.toggleExpanded(fileRow.file.path) }

      hasCursor: root.cursorActive && root.cursorItem === fileHeader
      foreground: root.foreground
      width: parent.width
      implicitHeight: fileLayout.implicitHeight + Style.spacing.rowPaddingX

      MouseArea {
        anchors.fill: parent
        hoverEnabled: true
        cursorShape: Qt.PointingHandCursor
        onEntered: root.setCursor(fileHeader)
        onClicked: fileHeader.activate()
      }

      RowLayout {
        id: fileLayout
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.verticalCenter: parent.verticalCenter
        anchors.leftMargin: Style.space(10)
        anchors.rightMargin: Style.space(8)
        spacing: Style.space(10)

        Text {
          textFormat: Text.PlainText
          text: fileRow.conflict ? "󰀦" : !fileRow.file ? "" : fileRow.file.status === "added" ? "󰐕" : fileRow.file.status === "deleted" ? "󰍴" : "󰏫"
          color: fileRow.conflict ? root.urgent : fileRow.statusColor
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
          horizontalAlignment: Text.AlignHCenter
          Layout.preferredWidth: Style.space(18)
          Layout.alignment: Qt.AlignVCenter
        }

        ColumnLayout {
          Layout.fillWidth: true
          spacing: Style.space(1)

          Text {
            textFormat: Text.PlainText
            Layout.fillWidth: true
            text: fileRow.file ? root.baseName(fileRow.file.path) : ""
            color: root.foreground
            font.family: root.fontFamily
            font.pixelSize: Style.font.body
            elide: Text.ElideRight
          }
          Text {
            textFormat: Text.PlainText
            Layout.fillWidth: true
            text: !fileRow.file ? "" : [fileRow.file.action ? strings.t("pull." + fileRow.file.action) : "",
              fileRow.file.reason || "", root.folderLabel(fileRow.file.path)]
              .filter(function(part) { return part !== "" }).join(" · ")
            visible: text !== ""
            color: fileRow.file && fileRow.file.action === "held" ? root.urgent : root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            elide: Text.ElideMiddle
          }
        }

        ScopeTag {
          scope: fileRow.file && fileRow.file.scope && fileRow.file.scope !== "common" ? fileRow.file.scope : ""
          Layout.alignment: Qt.AlignVCenter
        }

        Row {
          spacing: Style.space(6)
          Layout.alignment: Qt.AlignVCenter

          Text {
            textFormat: Text.PlainText
            visible: !!fileRow.file && fileRow.file.additions > 0 && !fileRow.file.binary
            text: fileRow.file ? "+" + root.n(fileRow.file.additions) : ""
            color: root.accent
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }
          Text {
            textFormat: Text.PlainText
            visible: !!fileRow.file && fileRow.file.deletions > 0 && !fileRow.file.binary
            text: fileRow.file ? "−" + root.n(fileRow.file.deletions) : ""
            color: root.urgent
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }
          Text {
            textFormat: Text.PlainText
            visible: !!fileRow.file && fileRow.file.binary
            text: strings.t("diff.binary")
            color: root.dim
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }
        }

        Text {
          textFormat: Text.PlainText
          text: "󰅂"
          rotation: fileRow.open ? 90 : 0
          color: root.dim
          font.family: root.fontFamily
          font.pixelSize: Style.font.bodySmall
          Layout.alignment: Qt.AlignVCenter
          Behavior on rotation { NumberAnimation { duration: Style.duration(120); easing.type: Easing.OutCubic } }
        }
      }
    }

    DiffBlock { visible: fileRow.open; file: fileRow.file }

    Row {
      visible: fileRow.conflict
      leftPadding: Style.space(38)
      spacing: Style.space(8)

      ActionButton {
        text: strings.t("conflict.keepLocal")
        selected: fileRow.choice === "local"
        onClicked: root.choose(fileRow.file.path, "local")
      }
      ActionButton {
        text: strings.t("conflict.takeRemote")
        selected: fileRow.choice === "remote"
        onClicked: root.choose(fileRow.file.path, "remote")
      }
    }
  }

  component DiffBlock: BorderSurface {
    id: diffBlock
    property var file: null
    readonly property var lines: file && file.lines ? file.lines : []
    width: parent ? parent.width : 0
    implicitHeight: diffColumn.implicitHeight + Style.space(8)
    color: Util.alpha(root.foreground, 0.03)
    borderSpec: Border.flat(Util.alpha(root.foreground, 0.12), 1)
    radius: Style.cornerRadius
    clip: true

    // Inset by the border so highlighted lines don't paint over it.
    Column {
      id: diffColumn
      x: diffBlock.borderLeft
      y: Style.space(4)
      width: parent.width - diffBlock.borderLeft - diffBlock.borderRight

      Text {
        textFormat: Text.PlainText
        visible: diffBlock.lines.length === 0
        x: Style.space(10)
        width: parent.width - Style.space(20)
        text: diffBlock.file && diffBlock.file.binary ? strings.t("diff.binaryNote") : strings.t("diff.noPreview")
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        topPadding: Style.space(4)
        bottomPadding: Style.space(4)
      }

      Repeater {
        model: diffBlock.lines

        Rectangle {
          required property var modelData
          readonly property string kind: modelData.t
          width: diffColumn.width
          height: diffLine.implicitHeight + Style.space(2)
          color: kind === "+" ? Util.alpha(root.accent, 0.12) : kind === "-" ? Util.alpha(root.urgent, 0.12) : "transparent"

          Text {
            id: gutter
            textFormat: Text.PlainText
            x: Style.space(6)
            y: Style.space(1)
            width: Style.space(12)
            text: kind === "+" || kind === "-" ? (kind === "-" ? "−" : "+") : ""
            color: kind === "+" ? root.accent : root.urgent
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
          }

          Text {
            id: diffLine
            textFormat: Text.PlainText
            x: gutter.x + gutter.width
            y: Style.space(1)
            width: parent.width - x - Style.space(6)
            text: modelData.s === "" ? " " : modelData.s
            color: kind === "@" || kind === "\\" ? root.dim : root.foreground
            font.family: root.fontFamily
            font.pixelSize: Style.font.caption
            wrapMode: Text.WrapAnywhere
            topPadding: kind === "@" ? Style.space(3) : 0
          }
        }
      }

      Text {
        textFormat: Text.PlainText
        visible: !!diffBlock.file && (diffBlock.file.omitted || 0) > 0
        x: Style.space(10)
        width: parent.width - Style.space(20)
        text: root.count("diff.omitted", diffBlock.file ? diffBlock.file.omitted || 0 : 0)
        color: root.dim
        font.family: root.fontFamily
        font.pixelSize: Style.font.caption
        topPadding: Style.space(4)
      }
    }
  }
}
