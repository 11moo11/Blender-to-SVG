//DESCRIPTION: Brings the latest Blender SVG export into this document and replaces the previous one.
// Blender Sync v1.6
#target illustrator

(function () {
    // ===== CONFIG =====
    var SCRIPT = { name: "Blender Sync", version: "1.6" };
    var DEFAULTS = {
        svgPath: "",
        debug: false
    };

    // ===== HELPERS (ES3-safe) =====
    function indexOf(arr, v) { for (var i = 0; i < arr.length; i++) if (arr[i] === v) return i; return -1; }
    function trim(s) { return String(s).replace(/^\s+|\s+$/g, ""); }
    function safeName(s) { return String(s).replace(/[^A-Za-z0-9_\-]+/g, "_"); }
    function now() { return new Date().getTime(); }
    function round(n, d) { var p = Math.pow(10, d || 2); return Math.round(n * p) / p; }
    function fmtArr(a) { if (!a || a.length === undefined) return String(a); var o = []; for (var i = 0; i < a.length; i++) o.push(typeof a[i] === "number" ? round(a[i]) : a[i]); return "[" + o.join(",") + "]"; }
    var APP = (function () { var n = app.name; return /InDesign/.test(n) ? "id" : /Photoshop/.test(n) ? "ps" : /Illustrator/.test(n) ? "ai" : "?"; })();

    // ===== DEBUG LOGGER =====
    var LOG = (function () {
        var on = false, lines = [], t0 = now(), counts = {}, tagCounts = {}, CAP = 150;
        var file = File(Folder.desktop + "/" + safeName(SCRIPT.name) + "_debug.log");
        function add(tag, msg) {
            if (!on) return;
            tagCounts[tag] = (tagCounts[tag] || 0) + 1;
            if (tagCounts[tag] === CAP + 1) { lines.push("[" + (now() - t0) + "ms] " + tag + " ...further " + tag + " lines suppressed"); return; }
            if (tagCounts[tag] > CAP) return;
            lines.push("[" + (now() - t0) + "ms] " + tag + " " + msg);
        }
        return {
            enable: function (b) { on = !!b; },
            isOn: function () { return on; },
            step: function (m) { add("STEP", m); },
            data: function (m) { add("DATA", m); },
            warn: function (m) { add("WARN", m); },
            count: function (k, n) { counts[k] = (counts[k] || 0) + (n === undefined ? 1 : n); },
            error: function (e) {
                var s = (e && e.message) ? e.message : String(e);
                if (e && e.line) s += " | line " + e.line;
                if (e && e.fileName) s += " | file " + File(e.fileName).name;
                try { s += " | stack: " + $.stack.replace(/\n+/g, ">").replace(/>$/, ""); } catch (x) {}
                add("ERROR", s);
            },
            flush: function (result, settings) {
                if (!on) return null;
                var out = [];
                out.push("=== DEBUG " + SCRIPT.name + " v" + SCRIPT.version + " ===");
                out.push("app: " + app.name + " " + app.version + " | os: " + $.os + " | date: " + new Date().toString());
                out.push("context: " + describeContext());
                out.push("settings: " + (settings ? settings.toSource() : "none"));
                out.push("--- log ---");
                out = out.concat(lines);
                out.push("--- summary ---");
                out.push("result=" + result + " time=" + (now() - t0) + "ms counts=" + counts.toSource());
                out.push("=== END ===");
                try {
                    file.encoding = "UTF-8"; file.lineFeed = "Unix";
                    file.open("w"); file.write(out.join("\n")); file.close();
                    return file;
                } catch (e) { return null; }
            }
        };
    })();

    function describeContext() {
        var s = [];
        try {
            if (APP === "id") {
                if (!app.documents.length) return "no document open";
                var d = app.activeDocument, vp = d.viewPreferences, sel = app.selection, types = [];
                for (var i = 0; i < sel.length && i < 10; i++) types.push(sel[i].constructor.name);
                s.push("doc=" + d.name, "pages=" + d.pages.length, "spreads=" + d.spreads.length,
                    "pageSize=" + round(d.documentPreferences.pageWidth) + "x" + round(d.documentPreferences.pageHeight),
                    "units=" + vp.horizontalMeasurementUnits.toString() + "/" + vp.verticalMeasurementUnits.toString(),
                    "sel=" + sel.length + "[" + types.join(",") + "]");
            } else if (APP === "ps") {
                if (!app.documents.length) return "no document open";
                var p = app.activeDocument;
                s.push("doc=" + p.name, "size=" + p.width.as("px") + "x" + p.height.as("px") + "px",
                    "res=" + p.resolution, "mode=" + p.mode.toString(), "layers=" + p.layers.length,
                    "activeLayer=" + p.activeLayer.name + "(" + p.activeLayer.typename + ")");
            } else if (APP === "ai") {
                if (!app.documents.length) return "no document open";
                var a = app.activeDocument, asel = a.selection, at = [];
                for (var j = 0; j < asel.length && j < 10; j++) at.push(asel[j].typename);
                s.push("doc=" + a.name, "artboards=" + a.artboards.length,
                    "activeArtboard=" + a.artboards.getActiveArtboardIndex(),
                    "ruler=" + a.rulerUnits.toString(), "sel=" + asel.length + "[" + at.join(",") + "]");
            }
        } catch (e) { s.push("contextError=" + e.message); }
        return s.join(" ");
    }

    // ===== SETTINGS MEMORY (remembers last-used values) =====
    var SETTINGS_FILE = File(Folder.userData + "/" + safeName(SCRIPT.name) + "_settings.txt");
    function loadSettings() {
        var s = {}, k;
        for (k in DEFAULTS) s[k] = DEFAULTS[k];
        try {
            if (SETTINGS_FILE.exists) {
                SETTINGS_FILE.open("r"); var saved = eval(SETTINGS_FILE.read()); SETTINGS_FILE.close();
                for (k in saved) if (DEFAULTS.hasOwnProperty(k) && typeof saved[k] === typeof DEFAULTS[k]) s[k] = saved[k];
            }
        } catch (e) {}
        return s;
    }
    function saveSettings(s) {
        try { SETTINGS_FILE.open("w"); SETTINGS_FILE.write(s.toSource()); SETTINGS_FILE.close(); } catch (e) {}
    }

    // ===== UI =====
    // Returns settings object, or null if cancelled.
    function showDialog(s) {
        var w = new Window("dialog", SCRIPT.name + " v" + SCRIPT.version);
        w.orientation = "column"; w.alignChildren = ["fill", "top"];

        var p = w.add("panel", undefined, "SVG from Blender"); p.alignChildren = ["fill", "top"];
        var path = p.add("edittext", undefined, s.svgPath); path.characters = 45;
        var browse = p.add("button", undefined, "Choose file\u2026");
        browse.onClick = function () {
            var f = File.openDialog("Choose the SVG exported from Blender", "*.svg");
            if (f) path.text = f.fsName;
        };
        p.add("statictext", undefined, "Replaces the last synced art. Your other layers are left alone.");

        var bottom = w.add("group"); bottom.alignment = ["fill", "bottom"];
        var dbg = bottom.add("checkbox", undefined, "Debug log");
        dbg.value = s.debug; dbg.helpTip = "Writes a troubleshooting log to your Desktop.";
        var spacer = bottom.add("group"); spacer.alignment = ["fill", "center"];
        var cancel = bottom.add("button", undefined, "Cancel", { name: "cancel" });
        var ok = bottom.add("button", undefined, "Run", { name: "ok" });

        if (w.show() !== 1) return null;

        s.svgPath = trim(path.text);
        s.debug = dbg.value;
        return s;
    }

    // ===== PRECHECKS =====
    // Return an error string for the user, or "" if OK.
    function precheck() { return ""; }

    function checkFile(path) {
        var f = File(path);
        if (path === "" || !f.exists) return "Choose the SVG file that Blender exported.";
        for (var i = 0; i < app.documents.length; i++) {
            var open = "";
            try { open = app.documents[i].fullName.fsName; } catch (e) {}
            if (open === f.fsName) return "That SVG is open as its own document. Close it, then run this again.";
        }
        return "";
    }

    // ===== CORE LOGIC =====
    var LAYER_NAMES = ["Blender", "Blender Bounced", "Blender Solid", "Blender Bounced Solid",
        "Blender On Top", "Blender Bounced On Top", "Blender On Top Solid", "Blender Bounced On Top Solid"];
    var GROUP_NAME = "BL-Sync";
    var notes = [];

    function startsWith(text, prefix) { return String(text).indexOf(prefix) === 0; }

    // The bottom-most item that sits directly on a layer, ignoring our own group.
    function lastDirectItem(layer) {
        for (var i = layer.pageItems.length - 1; i >= 0; i--) {
            var item = layer.pageItems[i];
            if (item.parent.typename === "Layer" && item.parent.name === layer.name && item.name !== GROUP_NAME) return item;
        }
        return null;
    }

    // Moves everything on a layer (and its sublayers) into one group, keeping stacking order.
    function gather(layer, group) {
        var item, i, guard = 100000;
        for (i = layer.layers.length - 1; i >= 0; i--) {
            var sub = group.groupItems.add();
            sub.name = layer.layers[i].name;
            gather(layer.layers[i], sub);
        }
        while ((item = lastDirectItem(layer)) && guard--) item.move(group, ElementPlacement.PLACEATBEGINNING);
    }

    function openSource(file) {
        LOG.step("openSource");
        var doc = app.open(file);
        var layers = [], i;
        for (i = 0; i < doc.layers.length; i++) layers.push(doc.layers[i]);
        var group = layers[0].groupItems.add();
        group.name = GROUP_NAME;
        for (i = layers.length - 1; i >= 0; i--) {
            var part = group.groupItems.add(); // added on top, so the last layer ends up lowest
            part.name = layers[i].name;
            gather(layers[i], part);
        }
        LOG.data("sourceLayers=" + layers.length + " parts=" + group.pageItems.length
            + " artboard=" + fmtArr(doc.artboards[0].artboardRect));
        return { doc: doc, group: group };
    }

    // Each version has its own layer, so all of them can live in one document.
    function layerName(path) {
        var found = /(_bounced)?(_ontop)?(_solid)?\.svg$/i.exec(path);
        return "Blender" + (found && found[1] ? " Bounced" : "") + (found && found[2] ? " On Top" : "") +
            (found && found[3] ? " Solid" : "");
    }

    function hideOtherVersions(doc, keep) {
        for (var i = 0; i < doc.layers.length; i++) {
            var name = doc.layers[i].name;
            if (name !== keep.name && indexOf(LAYER_NAMES, name) >= 0) {
                doc.layers[i].visible = false;
                LOG.data("hid=" + name);
            }
        }
    }

    function targetLayer(doc, name) {
        LOG.step("targetLayer");
        var i, layer = null;
        for (i = 0; i < doc.layers.length; i++) if (doc.layers[i].name === name) layer = doc.layers[i];
        if (!layer) {
            layer = doc.layers.add();
            layer.name = name;
            layer.zOrder(ZOrderMethod.SENDTOBACK); // your own art stays above
        }
        layer.locked = false;
        layer.visible = true;
        return layer;
    }

    // Old art is renamed before the new art arrives, and removed once it has.
    function renameGroups(layer, from, to) {
        var found = [], i;
        for (i = 0; i < layer.groupItems.length; i++) {
            var g = layer.groupItems[i];
            if (g.parent.typename === "Layer" && g.name === from) found.push(g);
        }
        for (i = 0; i < found.length; i++) found[i].name = to;
        return found;
    }

    function removeGroups(groups) {
        for (var i = 0; i < groups.length; i++) {
            groups[i].locked = false;
            groups[i].hidden = false;
            groups[i].remove();
        }
        LOG.data("replaced=" + groups.length);
    }

    function findNamed(item, prefix) {
        if (startsWith(item.name, prefix)) return item;
        if (item.typename === "GroupItem") {
            for (var i = 0; i < item.pageItems.length; i++) {
                var found = findNamed(item.pageItems[i], prefix);
                if (found) return found;
            }
        }
        return null;
    }

    var counts = { screen: 0, multiply: 0 };

    // Sets what a plain SVG import does not carry over.
    function styleItems(item, depth) {
        var name = String(item.name);
        if (depth < 4) LOG.data("item depth=" + depth + " type=" + item.typename + " name=" + name);
        if (startsWith(name, "BL-Light") || startsWith(name, "BL-Detail")) { item.blendingMode = BlendModes.SCREEN; counts.screen++; }
        else if (startsWith(name, "BL-Mask")) { item.blendingMode = BlendModes.MULTIPLY; counts.multiply++; }
        else if (startsWith(name, "BL-Shading")) {
            item.blendingMode = BlendModes.MULTIPLY; counts.multiply++;
            try { item.isIsolated = true; } catch (e) { LOG.warn("isolate failed " + name); }
        }
        else if (startsWith(name, "BL-Texture-Darken")) { item.blendingMode = BlendModes.MULTIPLY; }
        else if (startsWith(name, "BL-Texture-Lighten")) { item.blendingMode = BlendModes.COLORDODGE; }
        else if (startsWith(name, "BL-Spot")) { try { item.isIsolated = true; } catch (e) { LOG.warn("isolate failed " + name); } }
        else if (startsWith(name, "BL-Reference")) { item.hidden = true; }
        if (item.typename === "GroupItem") {
            for (var i = 0; i < item.pageItems.length; i++) styleItems(item.pageItems[i], depth + 1);
        }
    }

    function readText(file) {
        file.encoding = "UTF-8";
        file.open("r"); var text = file.read(); file.close();
        return text;
    }

    function core(s) {
        LOG.step("core");
        var file = File(s.svgPath), text = readText(file);
        var target = app.documents.length ? app.activeDocument : null;
        var source = openSource(file);
        try {
            var sourceBoard = source.doc.artboards[0].artboardRect;
            if (!target) {
                target = app.documents.add(DocumentColorSpace.RGB,
                    sourceBoard[2] - sourceBoard[0], sourceBoard[1] - sourceBoard[3]);
            }
            app.activeDocument = target;
            var layer = targetLayer(target, layerName(s.svgPath));
            hideOtherVersions(target, layer);
            var old = renameGroups(layer, GROUP_NAME, GROUP_NAME + "-old");
            var copy = source.group.duplicate(layer, ElementPlacement.PLACEATBEGINNING);
            // Line the camera frame up with the active artboard.
            var board = target.artboards[target.artboards.getActiveArtboardIndex()].artboardRect;
            var frame = findNamed(copy, "BL-Frame");
            var corner = frame ? [frame.geometricBounds[0], frame.geometricBounds[1]] : null;
            if (!corner) {
                LOG.warn("BL-Frame not found; using bounds");
                corner = [copy.geometricBounds[0], copy.geometricBounds[1]];
            }
            copy.translate(board[0] - corner[0], board[1] - corner[1]);
            LOG.data("board=" + fmtArr(board) + " corner=" + fmtArr(corner));
            styleItems(copy, 0);
            removeGroups(old);
            LOG.data("screen=" + counts.screen + " multiply=" + counts.multiply);
        } finally {
            source.doc.close(SaveOptions.DONOTSAVECHANGES);
            if (target) app.activeDocument = target;
        }
        if (text.indexOf("id=\"BL-Light") >= 0 && counts.screen === 0) {
            notes.push("The light groups could not be identified, so their Screen blending was not set.");
        }
        if (text.indexOf("id=\"BL-Mask") >= 0 && counts.multiply === 0) {
            notes.push("The spotlight masks could not be identified, so spotlight edges will look wrong.");
        }
        if (target.documentColorSpace === DocumentColorSpace.CMYK) {
            notes.push("This document is CMYK, where Screen blending looks different from Blender. "
                + "Use File > Document Color Mode > RGB while you work.");
        }
        for (var i = 0; i < notes.length; i++) LOG.warn(notes[i]);
    }

    // ===== ENVIRONMENT (speed + consistent units) =====
    var saved = {};
    function envSet() {
        if (APP === "id") {
            var sp = app.scriptPreferences;
            saved.redraw = sp.enableRedraw; saved.units = sp.measurementUnit; saved.ui = sp.userInteractionLevel;
            sp.enableRedraw = false;
            sp.measurementUnit = MeasurementUnits.POINTS;   // all numbers in points
            sp.userInteractionLevel = UserInteractionLevels.NEVER_INTERACT;
        } else if (APP === "ps") {
            saved.ruler = app.preferences.rulerUnits; saved.type = app.preferences.typeUnits; saved.dlg = app.displayDialogs;
            app.preferences.rulerUnits = Units.PIXELS; app.preferences.typeUnits = TypeUnits.POINTS;
            app.displayDialogs = DialogModes.NO;
        } else if (APP === "ai") {
            saved.ui = app.userInteractionLevel;
            app.userInteractionLevel = UserInteractionLevel.DONTDISPLAYALERTS;
        }
    }
    function envRestore() {
        try {
            if (APP === "id") {
                var sp = app.scriptPreferences;
                if (saved.redraw !== undefined) sp.enableRedraw = saved.redraw;
                if (saved.units !== undefined) sp.measurementUnit = saved.units;
                if (saved.ui !== undefined) sp.userInteractionLevel = saved.ui;
            } else if (APP === "ps") {
                if (saved.ruler !== undefined) app.preferences.rulerUnits = saved.ruler;
                if (saved.type !== undefined) app.preferences.typeUnits = saved.type;
                if (saved.dlg !== undefined) app.displayDialogs = saved.dlg;
            } else if (APP === "ai") {
                if (saved.ui !== undefined) app.userInteractionLevel = saved.ui;
            }
        } catch (e) {}
    }

    // ===== UNDO WRAPPER =====
    // Errors are caught inside so line numbers survive doScript/suspendHistory.
    var failure = null;
    function guarded(s) { return function () { try { core(s); } catch (e) { failure = e; LOG.error(e); } }; }
    function runWithUndo(s) {
        var fn = guarded(s);
        if (APP === "id") {
            app.doScript(fn, ScriptLanguage.JAVASCRIPT, undefined, UndoModes.ENTIRE_SCRIPT, SCRIPT.name);
        } else if (APP === "ps") {
            $.global.__adobeScriptRun = fn;
            app.activeDocument.suspendHistory(SCRIPT.name, "__adobeScriptRun()");
            $.global.__adobeScriptRun = undefined;
        } else {
            fn(); // Illustrator has no undo grouping
        }
    }

    // ===== MAIN =====
    var problem = precheck();
    if (problem) { alert(problem); return; }

    var settings = showDialog(loadSettings());
    if (!settings) return;
    var fileProblem = checkFile(settings.svgPath);
    if (fileProblem) { alert(fileProblem); return; }
    saveSettings(settings);
    LOG.enable(settings.debug);

    var result = "OK";
    try {
        envSet();
        runWithUndo(settings);
    } catch (e) {
        failure = failure || e; LOG.error(e);
    } finally {
        envRestore();
    }
    if (failure) result = "FAILED";
    var logFile = LOG.flush(result, settings);

    if (failure) {
        var msg = SCRIPT.name + " ran into a problem:\n" + (failure.message || failure);
        msg += logFile
            ? "\n\nA debug log was saved to your Desktop:\n" + logFile.name + "\nSend it to your AI assistant."
            : "\n\nTick \u201CDebug log\u201D, run again, and send the log file from your Desktop.";
        alert(msg);
    }
    else if (notes.length) alert(notes.join("\n\n"));
})();
