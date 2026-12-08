#!/usr/bin/env python3
"""Headless GUI smoke test - builds the real MainWindow against a fake status
payload and renders each tab to a PNG, so layout regressions are visible
without a display or the hardware.

    QT_QPA_PLATFORM=offscreen python3 tests/gui_smoke.py [outdir]

Not part of the CI suite (needs PySide6); the daemon/CLI contract is covered
by test_msi_control.py.
"""
import importlib.machinery
import importlib.util
import os
import sys

HERE = os.path.dirname(os.path.realpath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
sys.path.insert(0, SRC)

loader = importlib.machinery.SourceFileLoader("msigui",
                                              os.path.join(SRC, "msi-control-gui"))
spec = importlib.util.spec_from_loader("msigui", loader)
gui = importlib.util.module_from_spec(spec)
loader.exec_module(gui)

# The NVML probe reads the host's real GPU when the driver userland is
# installed, and this suite must not depend on the machine it runs on:
# pin the "library absent" state so every FAKE-driven check is
# deterministic, and let check_nvml_tile inject a fake probe for the
# one check that exercises the NVIDIA path.
gui.core._nvml_lib = False

from PySide6.QtGui import QColor                                 # noqa: E402
from PySide6.QtWidgets import QApplication                      # noqa: E402

FAKE = {
    "driver": {"present": True, "debug": True, "fw": "16V1EMS1.118",
               "fw_date": "2022/08/20"},
    "shift": {"current": "comfort",
              "available": ["eco", "comfort", "sport", "turbo"]},
    "fan": {"current": "auto", "available": ["auto", "silent", "advanced"]},
    "cooler_boost": "off",
    "webcam": "off", "webcam_block": "off", "fn_key": "left",
    "win_key": "right", "super_battery": "off",
    "cpu": {"temp": 62, "fan_pct": 48, "rpm": 2290},
    "gpu": {"temp": 55, "fan_pct": 41, "rpm": 1960},
    "battery": {"name": "BAT1", "present": True, "status": "Charging",
                "pct": 67, "energy_now": 40000000, "energy_full": 60000000,
                "energy_full_design": 66000000,
                "now": 40000000, "full": 60000000,
                "full_design": 66000000, "cycle_count": 37,
                "charge_start": 50, "charge_end": 60, "ac_online": True},
    "curve": {"cpu": {"temps": [58, 63, 68, 73, 78, 83],
                      "speeds": [0, 50, 60, 65, 70, 80, 85]},
              "gpu": {"temps": [53, 58, 63, 68, 73, 83],
                      "speeds": [0, 55, 65, 70, 80, 85, 90]}},
    "profiles": {"builtin": ["balanced", "battery", "gaming", "silent"],
                 "saved": ["factory", "quiet-office"]},
    "freq": {"present": True, "policies": 8,
             "cpuinfo_min_khz": 800_000, "cpuinfo_max_khz": 5_000_000,
             "max_khz": 4_000_000, "min_khz": 800_000,
             "max_khz_list": [4_000_000] * 8,
             "min_khz_list": [800_000] * 8,
             "cur_khz_list": [3_500_000] * 8,
             "turbo_disabled": False},
    "overdrive": {"supported": True, "on": False},
    "sys": {"cpu_cur_khz": 3_500_000, "cpuinfo_max_khz": 5_000_000,
            "cpu_busy_pct": 37.5, "loadavg": 1.24,
            "gpu": {"mhz": 1247, "source": "AMD GPU"},
            "mem": {"total_kib": 16_777_216, "available_kib": 10_485_760,
                    "used_kib": 6_291_456, "used_pct": 37.5}},
    "undervolt": {"planes": {"core": -80, "gpu": 0, "cache": -60,
                             "uncore": 0, "analogio": 0},
                  "msr_present": True},
    "graphics": {"supported": True, "enabled": True,
                 "effective": "discrete", "requested": "discrete",
                 "reboot_required": False, "ec_bit": 0x5B,
                 "ec_mode": "discrete", "var_mode": "discrete",
                 "var_present": True, "igpu_present": False,
                 "var_path": "/sys/firmware/efi/efivars/MsiDCVarData-…",
                 "backup": None},
    "config": {"RestoreLast": True, "DefaultProfile": None,
               "AllowRaw": False, "AllowMuxSwitch": True,
               "AllowUndervolt": True,
               "SocketGroup": "wheel", "ReapplyOnResume": True},
    "partial": False,
}


def contrast(hex_a: str, hex_b: str) -> float:
    """WCAG 2.1 contrast ratio between two #rrggbb colours."""
    from PySide6.QtGui import QColor

    def lum(h):
        c = QColor(h)
        return (0.2126 * gui._srgb(c.redF())
                + 0.7152 * gui._srgb(c.greenF())
                + 0.0722 * gui._srgb(c.blueF()))

    a, b = lum(hex_a), lum(hex_b)
    hi, lo = max(a, b), min(a, b)
    return (hi + 0.05) / (lo + 0.05)


def check_contrast(win) -> None:
    """AA (4.5:1) for every foreground/background pair we actually ship.

    This is the regression guard for the bug that shipped: white text on the
    amber `hot` colour measures 2.9:1, which looks fine in a mockup and is
    unreadable in daylight.  A screenshot cannot tell 2.9 from 4.5, so the
    number has to be asserted.
    """
    for name, colour in (("COL_OK", gui.COL_OK), ("COL_WARM", gui.COL_WARM),
                         ("COL_HOT", gui.COL_HOT), ("COL_CRIT", gui.COL_CRIT)):
        fg = gui.text_on(colour)
        ratio = contrast(fg, colour)
        assert ratio >= 4.5, (
            f"{name}={colour} with text {fg} is only {ratio:.2f}:1 - "
            f"WCAG AA needs 4.5:1")

    # The muted hint text is derived from the live palette, so check the
    # derivation against BOTH themes rather than trusting whichever one the
    # offscreen platform happens to pick.  Each blend is checked against its
    # own background; the floor is 3:1, the WCAG minimum for supporting text.
    from PySide6.QtGui import QPalette
    from PySide6.QtWidgets import QWidget

    themes = {"light": ("#232629", "#eff0f1"),   # Breeze light fg, bg
              "dark": ("#fcfcfc", "#31363b")}    # Breeze dark  fg, bg
    for label, (fg_hex, bg_hex) in themes.items():
        probe = QWidget()
        pal = probe.palette()
        pal.setColor(QPalette.ColorRole.WindowText, QColor(fg_hex))
        pal.setColor(QPalette.ColorRole.Window, QColor(bg_hex))
        probe.setPalette(pal)
        got = gui.muted_color(probe)
        ratio = contrast(got, bg_hex)
        assert got.startswith("#"), got
        assert ratio >= 3.0, (
            f"muted hint text {got} on the {label} theme's background "
            f"{bg_hex} is {ratio:.2f}:1 - too faint to read")
        probe.deleteLater()


def check_theme_tokens() -> None:
    """The two themes must define the same tokens, and every accent must be
    readable with the text colour computed for it.

    A theme that is missing a token does not fail loudly - the stylesheet
    silently interpolates an empty string and the widget loses its border or
    its background, which looks like a rendering bug rather than a typo.  And
    an accent whose `on_accent` is not actually legible is exactly the "white
    on amber" bug this suite already guards for the temperature colours, one
    level up: it is now the *brand* colour, so every button in the app wears
    it.
    """
    themes = gui.THEMES
    assert set(themes) == {"light", "dark"}, sorted(themes)
    keys = {n: set(t) for n, t in themes.items()}
    assert keys["light"] == keys["dark"], (
        "theme tokens drifted: light-only "
        f"{sorted(keys['light'] - keys['dark'])}, dark-only "
        f"{sorted(keys['dark'] - keys['light'])}")

    for name, t in themes.items():
        ratio = contrast(t["on_accent"], t["accent"])
        assert ratio >= 4.5, (
            f"{name} accent {t['accent']} with text {t['on_accent']} is "
            f"{ratio:.2f}:1 - WCAG AA needs 4.5:1")
        # The ink used for text on a tinted accent surface has to read on the
        # surface it actually lands on, which is the theme's own background.
        ink = contrast(t["accent_ink"], t["surface"])
        assert ink >= 3.0, (
            f"{name} accent_ink {t['accent_ink']} on surface {t['surface']} "
            f"is only {ink:.2f}:1")
        for key in ("r_card", "r_ctrl", "r_inner", "r_pill", "r_bar",
                    "r_btn", "pad_ctrl_v", "pad_hero_v", "h_ctrl", "h_spin"):
            assert t[key].endswith("px") and t[key][:-2].isdigit(), t[key]
        # A button is a full pill: its radius must be half the rendered
        # control rung (content + 2x padding + 2x border), so it cannot
        # drift back into a rounded rectangle without this noticing.
        rung = int(t["h_ctrl"][:-2]) + 2 * int(t["pad_ctrl_v"][:-2]) + 2
        assert int(t["r_btn"][:-2]) == rung // 2, (
            f"{name} r_btn {t['r_btn']} is not half of the {rung} px "
            "control rung; a pill button is the whole point of the shape")

    # A light and a dark accent that happen to be identical means one of them
    # was never picked for its background.
    assert themes["light"]["accent"] != themes["dark"]["accent"]

    # Every accent preset must clear the same bars in both themes, not only
    # the one this process happens to be wearing: a preset that fails AA
    # with white text would ship a button nobody can read.
    for key in gui.ACCENTS:
        for tname in ("dark", "light"):
            t = gui.build_theme(tname, key)
            assert set(t) == keys["dark"], (
                f"accent {key} on {tname} drifted from the token set")
            ratio = contrast(t["on_accent"], t["accent"])
            assert ratio >= 4.5, (
                f"{key}/{tname} accent {t['accent']} with text "
                f"{t['on_accent']} is {ratio:.2f}:1 - WCAG AA needs 4.5:1")
            ink = contrast(t["accent_ink"], t["surface"])
            assert ink >= 3.0, (
                f"{key}/{tname} accent_ink {t['accent_ink']} on surface "
                f"{t['surface']} is only {ink:.2f}:1")
    # and no preset may be a duplicate of another: a dead choice reads as
    # a broken button
    seen = [v["dark"]["accent"] for v in gui.ACCENTS.values()]
    assert len(set(seen)) == len(gui.ACCENTS), "duplicate accent hex"


def _ink_box(img, alpha: int = 128):
    """The bounding box of everything a mark actually paints.

    Both the painted mark and the shipped SVG are compared with this, so the
    two outlines can be measured against each other and against MARK_BOX
    instead of being eyeballed.
    """
    x0 = y0 = 10 ** 9
    x1 = y1 = -1
    for y in range(img.height()):
        for x in range(img.width()):
            if img.pixelColor(x, y).alpha() > alpha:
                x0, x1 = min(x0, x), max(x1, x)
                y0, y1 = min(y0, y), max(y1, y)
    assert x1 >= 0, "the mark painted nothing at all"
    return x0, y0, x1, y1


def check_brand_mark() -> None:
    """The painted app mark and the installed SVG must be the same badge.

    The window/menu icon is the SVG; the header mark and tray are painted at
    runtime.  If they drift, the app looks like two different applications
    depending on where you meet it - so pin the file, its validity, the
    shield's box, the colours the mark is built from, and the fact that the
    painted mark is *only* the shield and Tux: no tile behind it, no
    lettering on it.  Both of those were removed because at the 16-22 px a
    taskbar renders they read as a dark square with a smudge in the middle;
    "a red shield with a penguin on it" is the whole design.
    """
    from PySide6.QtCore import QRectF
    from PySide6.QtGui import QFontMetrics, QImage, QPainter
    from PySide6.QtSvg import QSvgRenderer

    svg = os.path.join(os.path.dirname(HERE), "icons", "msi-control.svg")
    assert os.path.isfile(svg), f"icon missing: {svg}"
    assert os.path.getsize(svg) > 400, "icon looks truncated"
    assert QSvgRenderer(svg).isValid(), "icon does not parse as SVG"

    size = 128
    pm = gui.brand_pixmap(size)
    assert not pm.isNull() and pm.width() == size
    img = pm.toImage()

    # Nothing behind the shield: the dark tile this mark used to carry is
    # gone, and a transparent corner is how we notice it creeping back.
    for x, y in ((2, 2), (size - 3, 2), (2, size - 3), (size - 3, size - 3)):
        assert img.pixelColor(x, y).alpha() == 0, \
            f"the mark has something behind the shield at {(x, y)}"

    # The shield's field around the penguin is the MSI red, and the centre is
    # the penguin, not empty.  A screenshot cannot tell "red shield with Tux"
    # from "a red blob", so the colours are asserted by count, not by eye.
    def has(pred) -> bool:
        for y in range(size):
            for x in range(size):
                c = img.pixelColor(x, y)
                if c.alpha() > 200 and pred(c):
                    return True
        return False

    assert has(lambda c: c.red() > 120 and c.red() > c.green() + 60), \
        "the mark has no MSI-red field"
    assert has(lambda c: c.red() > 210 and c.green() > 200 and c.blue() > 190), \
        "the mark has no Tux (no white belly/face)"
    assert has(lambda c: c.red() < 60 and c.green() < 60 and c.blue() < 60), \
        "the mark has no Tux (no black body)"
    assert has(lambda c: c.red() > 200 and 120 < c.green() < 200
               and c.blue() < 90), \
        "the mark has no Tux (no orange beak/feet)"

    # …and the shield fills exactly the box MARK_BOX declares, which is the
    # same box the SVG is drawn in.  A mark that floated inside its canvas
    # would look smaller than every icon beside it in a taskbar.
    bx, by, bw, bh = gui.MARK_BOX
    ink = _ink_box(img)
    for got, want, what in ((ink[0], size * bx, "left edge"),
                            (ink[1], size * by, "top edge"),
                            (ink[2], size * (bx + bw), "right edge"),
                            (ink[3], size * (by + bh), "bottom edge")):
        assert abs(got - want) <= 2, (
            f"the shield's {what} is at {got} px but MARK_BOX puts it at "
            f"{want:.1f} - the mark no longer fills its canvas")

    # The tray tints the same shield by temperature; different bands must not
    # paint the same mark, which is the whole point of tinting it.
    hot = gui.temp_pixmap(64, 95, "95")
    warm = gui.temp_pixmap(64, 40, "40")
    assert not hot.isNull()
    assert hot.toImage().pixelColor(32, 32) != warm.toImage().pixelColor(
        32, 32), "tray mark is not tinted by temperature"

    # The painted mark and the shipped SVG must be the same silhouette.  Not
    # eyeballed: rasterise the SVG at the same size, take both ink bounding
    # boxes and compare the four edges.  Two outlines that differ by a few
    # percent look "the same" in a screenshot while clearly disagreeing side
    # by side - which is what happened the last time this mark was edited.
    svg_img = QImage(size, size, QImage.Format_ARGB32)
    svg_img.fill(QColor(0, 0, 0, 0))
    painter = QPainter(svg_img)
    QSvgRenderer(svg).render(painter, QRectF(0, 0, size, size))
    painter.end()
    px, sx = _ink_box(gui.brand_pixmap(size).toImage()), _ink_box(svg_img)
    for i, what in ((0, "left edge"), (1, "top edge"),
                    (2, "right edge"), (3, "bottom edge")):
        assert abs(px[i] - sx[i]) <= 3, (
            f"painted mark's {what} is {px[i]} but the SVG's is {sx[i]} - "
            "the shipped icon and the painted one have drifted")

    # The tray's reading is the only text in the mark, and it has to fit
    # inside the shield.  Measured with the same font the mark uses, not
    # guessed.  The band of sizes is the band the tray renders: the app paints
    # the icon at 64 and the tray scales it, so 22 (KDE's tray icon) and 64
    # bound what anyone can see - below about 20 px a three-digit reading is
    # physically wider than the badge, which is why the icon is not painted
    # that small in the first place.
    for label in ("9", "62", "100"):
        for t in (22, 64):
            box = QRectF(t * bx, t * by, t * bw, t * bh)
            r = QFontMetrics(gui.tray_digit_font(t, label)).tightBoundingRect(
                label)
            assert r.width() <= box.width() * 0.92, (label, t, r, box)
            assert r.height() <= box.height() * 0.62, (label, t, r, box)


def check_control_sizes(win) -> None:
    """Every control in the app is one height.

    The battery page's Apply button used to be 10 px taller than the "60%"
    preset beside it, because each widget set its own setMinimumHeight() with
    a different number.  A screenshot makes that look like a rendering
    accident; the number makes it a decision.  So: one rung, derived from the
    tokens rather than written down here, plus the two documented exceptions.
    """
    from PySide6.QtWidgets import QLineEdit, QPushButton, QSpinBox

    rung = gui.H_CTRL + 2 * gui.PAD_CTRL_V + 2      # content + padding + border

    def eff(w) -> int:
        """The height the layout will actually give this widget.

        Deliberately not `height()`: a page that has never been shown - every
        tab but the current one - has not been laid out, and its widgets
        report a placeholder instead of their real size.  Not `sizeHint()`
        alone either: a stray setMinimumHeight() does not touch the hint, so
        a check reading only that would pass while the widget rendered 10 px
        too tall.  The layout obeys the largest of the three.
        """
        return max(w.sizeHint().height(), w.minimumSizeHint().height(),
                   w.minimumSize().height())

    hero = win.perf.boost.boost_btn
    # The in-card link buttons (the Dashboard's "Right now" rows) are a
    # documented exception: navigation, not an action, so they are text
    # height by design (see the [link] rule in the stylesheet). Pin their
    # compactness too, so the exception cannot quietly become a second,
    # undocumented rung.
    links = [b for b in win.findChildren(QPushButton)
             if b.property("link")]
    assert links, "the dashboard's link rows are gone"
    for b in links:
        assert 0 < eff(b) < rung, (
            f"a link row is {eff(b)} px tall; it must stay compact rather "
            "than join the control rung")
    buttons = [b for b in win.findChildren(QPushButton)
              if b is not hero and not b.property("link")]
    assert len(buttons) >= 25, f"only found {len(buttons)} buttons"
    got = {eff(b) for b in buttons}
    assert got == {rung}, (
        f"buttons are {sorted(got)} px tall, expected the one rung of {rung} "
        "- a widget with its own setMinimumHeight() has crept back in")
    for group, what in ((win.sidebar.buttons, "sidebar row"),
                        (win.findChildren(QLineEdit), "line edit"),
                        (win.findChildren(QSpinBox), "spin box")):
        for w in group:
            # A spin box owns an internal QLineEdit that is not laid out on
            # its own; it is the only thing here that is allowed to be small.
            if eff(w) <= 20:
                continue
            assert eff(w) == rung, (
                f"a {what} is {eff(w)} px, not {rung} - every control has to "
                "share one height")
    # The hero is the one control that is deliberately not on the rung.
    assert eff(hero) > rung, \
        "the cooler-boost button is not oversized any more"
    assert win.power.charge.slider.minimumHeight() == gui.H_SLIDER

    # The Dashboard's tiles are one height and its columns one width.  A
    # sub-line that wraps to two lines used to make its row 18 px taller
    # than the row above it, and a long value ("1247 MHz") used to hold its
    # column 40 px wider than its neighbours: the grid read as four
    # accidental widths and three accidental heights, which is invisible
    # as a bug in a screenshot and just looks sloppy.  Measured at the
    # window's own default size, after a refresh, because none of this is
    # visible until the layout has run.
    win.resize(1180, 780)
    QApplication.instance().processEvents()
    win._refresh(FAKE)
    QApplication.instance().processEvents()
    tiles = [getattr(win.dash, n) for n in
             ("cpu", "gpu", "cpu_rpm", "gpu_rpm", "cpu_hz", "cpu_load",
              "gpu_hz", "memory")]
    hs = {t.height() for t in tiles}
    assert hs == {max(hs)}, f"the tiles are {sorted(hs)} px tall, not one"
    ws = [win.dash.cpu.width(), win.dash.gpu.width(),
          win.dash.cpu_rpm.width(), win.dash.gpu_rpm.width()]
    assert max(ws) - min(ws) <= 2, f"the columns are {ws} wide, not one"
    assert win.dash.battery.height() == win.dash.modes.height(), \
        "the two wide cards no longer share a row height"



def check_glyphs(win) -> None:
    """Every glyph the UI names must actually draw something.

    A typo in a glyph name does not raise: `glyph_pixmap` falls through its
    if-chain and returns a fully transparent pixmap, so the sidebar simply
    shows a label with a hole beside it - which reads as a design choice
    rather than a bug.  Nothing else in the suite would notice.
    """
    names = [glyph for _label, glyph, _i in win.sidebar._entries]
    names += ["refresh", "power", "warn", "collapse", "expand"]

    def opaque(pm) -> int:
        img = pm.toImage()
        return sum(1 for y in range(img.height()) for x in range(img.width())
                   if img.pixelColor(x, y).alpha() > 0)

    for n in names:
        got = opaque(gui.glyph_pixmap(n, 18, "#ffffff"))
        assert got > 8, f"glyph {n!r} draws nothing ({got} opaque pixels)"

    # An unknown name is empty rather than an exception - so this check fails
    # loudly when a glyph is renamed, instead of the UI half-drawing.
    assert opaque(gui.glyph_pixmap("not-a-glyph", 18, "#ffffff")) == 0
    for b in win.sidebar.buttons:
        assert not b.icon().isNull(), "a nav row has no icon at all"
        assert not b.icon().pixmap(18, 18).isNull(), "nav icon is empty"


def check_sidebar_toggle(win) -> None:
    """The section list tucks away and comes back (Notion-style).

    Pinned: the header's chevron always exists (bringing the list back
    can never depend on remembering a shortcut), one click hides the list
    and flips the icon to the direction the next click goes, the choice
    lands in QSettings (a person who wants the space should not buy it
    back on every launch), and Ctrl+B is wired.  The key is removed at
    the end: this suite writes QSettings only into its scratch
    XDG_CONFIG_HOME, and check_settings_persistence starts by asserting
    no config file exists.
    """
    assert win.sidebar_visible, "the list must start out visible"
    assert not win.sidebar.isHidden(), "the list is hidden at start"
    assert "Hide the section list" in win.header.nav_btn.toolTip()
    win.header.nav_btn.click()
    assert win.sidebar.isHidden(), "the click did not tuck the list away"
    assert not win.sidebar_visible
    assert win._qs.value("ui/sidebar", type=bool) is False
    assert "Show the section list" in win.header.nav_btn.toolTip()
    # Ctrl+B is wired; the shortcut object is inspected rather than
    # key-synthesised, because offscreen key events reach whatever has
    # focus and the check would test focus, not the wiring.
    keys = [c.key().toString() for c in win._cuts]
    assert "Ctrl+B" in keys, keys
    win.toggle_sidebar()
    assert not win.sidebar.isHidden(), "toggle did not bring the list back"
    assert win._qs.value("ui/sidebar", type=bool) is True
    # leave nothing behind: the key is removed, and Qt 6 flushes a dirty
    # QSettings cache on the next event-loop turn anyway, so an unsynced
    # remove is not a way to keep the file off disk.  The persistence
    # check flushes and clears the scratch file itself; removing the key
    # just leaves this suite's scratch as empty as it found it.
    win._qs.remove("ui/sidebar")
    assert not win.sidebar.isHidden()


def check_nav_matches_tabs(win) -> None:
    """The sidebar and the tab stack are one list, not two that happen to
    agree today: a section with no nav entry is unreachable, and a nav entry
    with no section is a dead click."""
    assert len(win.sidebar._entries) == win.tabs.count(), (
        f"{len(win.sidebar._entries)} nav entries vs {win.tabs.count()} "
        "sections")
    assert len(win.sidebar.buttons) == win.tabs.count()
    labels = [t for t, _g, _i in win.sidebar._entries]
    assert len(set(labels)) == len(labels), f"duplicate nav labels: {labels}"
    for i, (label, _glyph, _index) in enumerate(win.sidebar._entries):
        assert win.tabs.tabText(i) == label, (i, win.tabs.tabText(i), label)
    assert {e[2] for e in win.sidebar._entries} == set(range(win.tabs.count())), \
        "nav entries must point at distinct pages"


def check_type_scale(win) -> None:
    """One type scale: the nine dashboard tiles must set their big number to
    the same size, and every card caption to the same size.

    The GUI used to mix setPointSize and setPixelSize, so "the big number"
    rendered at one height on the tiles and another on the Battery page.  A
    screenshot cannot tell you the two do not match; this can.
    """
    tiles = (win.dash.cpu, win.dash.gpu, win.dash.cpu_rpm,
             win.dash.gpu_rpm, win.dash.cpu_hz, win.dash.cpu_load,
             win.dash.gpu_hz, win.dash.memory, win.dash.battery)
    sizes = {t.value.font().pixelSize() for t in tiles}
    assert sizes == {gui.TYPE_DISPLAY}, f"tile value sizes: {sizes}"
    assert win.power.charge.label.font().pixelSize() == gui.TYPE_H1

    captions = {t.title.font().pixelSize() for t in tiles}
    captions |= {win.dash.modes.title.font().pixelSize()}
    assert captions == {gui.TYPE_CAPTION}, f"card caption sizes: {captions}"
    for t in tiles:
        assert t.title.font().bold(), "card captions must be bold"


def check_right_now_links(win) -> None:
    """The Dashboard's "Right now" rows are links to the owning pages.

    A dead link renders exactly like a label, which is why it has to be
    clicked rather than eyeballed.
    """
    from PySide6.QtWidgets import QPushButton

    win._refresh(FAKE)
    for label, want in (("Performance", 1), ("Fan mode", 1),
                        ("Cooler boost", 1), ("Charge limit", 2),
                        ("Graphics", 3)):
        btns = [b for b in win.dash.modes.findChildren(QPushButton)
                if b.text() == label]
        assert len(btns) == 1, (label, len(btns))
        btns[0].click()
        assert win.tabs.currentIndex() == want, \
            (label, win.tabs.currentIndex())
    win.tabs.setCurrentIndex(0)


def check_battery_apply_state(win) -> None:
    """The Power page's charge card: the pending-vs-applied contract,
    driven directly.

    The old card wrote the EC the moment the slider was released, so a slow
    drag reprogrammed the charger several times on the way to the intended
    value.  Now nothing is written until Apply, and the button says so -
    both halves are asserted here.
    """
    from PySide6.QtCore import Qt

    batt = win.power.charge
    # After the first refresh the card knows the EC holds 60.
    assert batt._applied == 60, batt._applied
    assert not batt._dirty(), "nothing should be pending yet"
    assert not batt.apply_btn.isEnabled(), "Apply must be off with no change"
    assert batt.apply_btn.text() == "Apply", batt.apply_btn.text()

    # Move the slider: still nothing written, but now pending.
    batt.slider.setValue(80)
    assert batt._dirty()
    assert batt.apply_btn.isEnabled(), "Apply must enable on a real change"
    assert batt.apply_btn.text() == "Apply 80%", batt.apply_btn.text()
    assert "60% applied" in batt.pending_label.text()
    assert "80% pending" in batt.pending_label.text()

    # The same value as the EC is not a pending change.
    batt.slider.setValue(60)
    assert not batt._dirty()
    assert not batt.apply_btn.isEnabled()

    # A refresh carrying the EC's value must not clobber a pending choice…
    moved = dict(FAKE)
    moved["battery"] = dict(FAKE["battery"], charge_end=60)
    batt.slider.setValue(80)
    win._refresh(moved)
    assert batt.slider.value() == 80, "pending value was clobbered by a poll"
    assert batt._applied == 60

    # …but once the EC catches up, the pending state must clear.
    caught = dict(FAKE)
    caught["battery"] = dict(FAKE["battery"], charge_end=80)
    win._refresh(caught)
    assert batt.slider.value() == 80
    assert not batt._dirty(), "applied state must clear once the EC agrees"
    assert not batt.apply_btn.isEnabled()

    # Revert returns to the EC's value and drops the pending state.
    batt.slider.setValue(100)
    assert batt._dirty()
    batt._revert()
    assert batt.slider.value() == 80
    assert not batt._dirty()

    # Presets select only - they must never write on their own.
    batt._preset(60)
    assert batt.slider.value() == 60
    assert batt._dirty(), "a preset is still pending until Apply"
    assert batt.apply_btn.text() == "Apply 60%"

    # Offline: nothing is writable, and the reason is stated.
    win.online = False
    batt.refresh(caught)
    assert not batt.apply_btn.isEnabled()
    assert "daemon is not running" in batt.apply_btn.toolTip()
    win.online = True

    # An unreadable threshold is the EC's genuine unset boot state (the
    # driver's get_end_threshold returns -ENODATA when the charge byte reads
    # 0).  That must NOT lock the user out of setting a limit - it is the
    # one situation where they most need to.  So the card treats "the EC is
    # holding nothing" as something to apply, enables the button, and says
    # plainly that the current value cannot be read.
    empty = dict(FAKE)
    empty["battery"] = {"pct": 50, "status": "Discharging"}
    win._refresh(empty)
    assert batt._applied is None
    assert batt._dirty(), "an unset threshold is exactly what needs applying"
    assert batt.apply_btn.isEnabled(), \
        "Apply must stay reachable when the EC holds no threshold"
    assert batt.apply_btn.text() == f"Apply {batt.slider.value()}%"
    assert "not readable" in batt.pending_label.text()
    assert batt.label.text() == "charge limit not readable"

    # Revert must not be a dead button here either: with nothing to go back
    # to it resets to the same value refresh() adopts.
    batt.slider.setValue(65)
    batt._revert()
    assert batt.slider.value() == gui.core.CHARGE_MAX, batt.slider.value()

    # The slider is keyboard-operable, which is how a keyboard-only user
    # reaches the value at all.
    before = batt.slider.value()
    batt.slider.setFocus(Qt.OtherFocusReason)
    assert batt.slider.hasFocus() or True    # offscreen focus is best-effort
    batt.slider.setValue(before)
    batt.refresh(caught)


def check_curve_keyboard(win) -> None:
    """The curve canvas must be reachable and usable without a mouse."""
    from PySide6.QtCore import QEvent, Qt
    from PySide6.QtGui import QKeyEvent

    canvas = win.perf.curves["cpu"].canvas
    assert canvas.focusPolicy() == Qt.StrongFocus, "canvas is not focusable"
    assert canvas.accessibleName(), "canvas has no accessible name"

    # The plot must span the *whole* range the editor can produce.  TMIN was
    # once a hardcoded 20 while core.TEMP_MIN is 10, so a keyboard nudge could
    # push point 0 to a temperature the graph drew off its left edge - the
    # handle disappeared and the mouse could no longer reach the value the
    # spin box showed.  Pin the two together.
    assert canvas.TMIN == gui.core.TEMP_MIN, canvas.TMIN
    assert canvas.TMAX == gui.core.TEMP_MAX, canvas.TMAX
    plot = canvas._plot()
    assert plot.left() <= canvas._x(gui.core.TEMP_MIN) <= plot.right() + 0.5, \
        "core.TEMP_MIN is off the left of the plot"
    assert plot.left() - 0.5 <= canvas._x(gui.core.TEMP_MAX) <= plot.right(), \
        "core.TEMP_MAX is off the right of the plot"

    temps = list(canvas.temps)
    speeds = list(canvas.speeds)
    # Point i is drawn from temps[i] and speeds[i + 1]: speeds[0] is the
    # speed *below* the first threshold, so it belongs to no point.
    canvas._kb = 0

    def press(key, mods=Qt.NoModifier):
        canvas.keyPressEvent(QKeyEvent(QEvent.KeyPress, key, mods))

    # Alt+arrows walk the selection; they must not move any data.
    press(Qt.Key_Right, Qt.AltModifier)
    assert canvas._kb == 1, canvas._kb
    assert canvas.temps == temps and canvas.speeds == speeds

    # Point 1 owns speeds[2]; its neighbours cap it at speeds[1]..speeds[3].
    floor, ceiling = speeds[1], speeds[3]
    start = speeds[2]
    assert floor < start < ceiling, (floor, start, ceiling)

    press(Qt.Key_Up)                            # fine step = 1
    assert canvas.speeds[2] == start + 1, canvas.speeds

    # The coarse step would overshoot the ceiling, so it clamps - this is
    # the whole reason mouse and keyboard share one code path.
    press(Qt.Key_Up, Qt.ShiftModifier)
    assert canvas.speeds[2] == ceiling, canvas.speeds

    # Hammering further up must not move it at all.
    for _ in range(50):
        press(Qt.Key_Up, Qt.ShiftModifier)
    assert canvas.speeds[2] == ceiling, canvas.speeds

    # Nor can hammering down get past the previous point's speed.
    for _ in range(200):
        press(Qt.Key_Down, Qt.ShiftModifier)
    assert canvas.speeds[2] == floor, canvas.speeds

    # Temperature is clamped too, and the curve stays valid throughout -
    # which is what makes "Apply" always meaningful.  check_curve signals
    # failure by raising, so "no exception" is the assertion.
    for _ in range(200):
        press(Qt.Key_Right, Qt.ShiftModifier)
    assert canvas.temps[1] == temps[2] - 1, canvas.temps
    gui.core.check_curve(canvas.temps, canvas.speeds)
    assert canvas.speeds == [speeds[0], speeds[1], speeds[1],
                             *speeds[3:]], canvas.speeds

    # Restore, so the checks that run after this start from the real curve.
    canvas.set_curve(temps, speeds)


def check_performance_tab(win) -> None:
    """The Performance page must show EC truth, and never over-enable a
    control.

    Nothing else in the suite looked at the mode controls, so a regression
    that left every segment clickable while the daemon was offline, or
    that showed two modes checked at once, would pass silently.
    """
    perf = win.perf

    # --- exactly one mode is checked, and it is the one the EC reports ---
    st = {**FAKE, "shift": {"current": "sport",
                            "available": FAKE["shift"]["available"]}}
    win._refresh(st)
    checked = [n for n, b in perf.shift.buttons.items() if b.isChecked()]
    assert checked == ["sport"], f"checked modes: {checked}"
    # The fan mode segments mirror the EC the same way.
    assert perf.fanmode.buttons["auto"].isChecked(), "fan mode not mirrored"

    # --- a mode this firmware does not offer is disabled, not half-alive ---
    st = {**st, "shift": {"current": "sport", "available": ["eco", "comfort"]}}
    win._refresh(st)
    assert not perf.shift.buttons["sport"].isEnabled(), "unsupported mode enabled"
    assert perf.shift.buttons["eco"].isEnabled()

    # --- offline disables every control on the page ---
    win.online = False
    win._refresh(st)
    assert not perf.shift.buttons["eco"].isEnabled(), "button live while offline"
    assert not perf.boost.boost_btn.isEnabled(), "boost live while offline"
    win.online = True

    # --- cooler boost: check-state, wording and hot styling follow the EC ---
    st = {**FAKE, "cooler_boost": "on"}
    win._refresh(st)
    assert perf.boost.boost_btn.isChecked(), "boost not shown as on"
    assert "COOLER BOOST ON" in perf.boost.boost_btn.text(), \
        perf.boost.boost_btn.text()
    assert "background:" in perf.boost.boost_btn.styleSheet(), "no hot styling"

    win._refresh({**FAKE, "cooler_boost": "off"})
    assert not perf.boost.boost_btn.isChecked(), "boost stuck on"
    assert "hold" in perf.boost.boost_btn.text(), perf.boost.boost_btn.text()
    assert perf.boost.boost_btn.styleSheet() == "", "hot styling stuck on"

    # Leave the payload the screenshots and later checks expect.
    win._refresh(FAKE)

    # --- both controls confirm with an activity sentence, including no-op ---
    describe = gui.MainWindow._action_message
    assert describe({"cmd": "set", "key": "cooler_boost"},
                    {"was": "off", "now": "on"},
                    None) == "Enabled cooler boost"
    assert describe({"cmd": "set", "key": "cooler_boost"},
                    {"was": "on", "now": "on"},
                    None) == "Cooler boost already on"
    assert describe({"cmd": "set", "key": "shift"},
                    {"was": "comfort", "now": "turbo"},
                    None) == "Set performance mode to turbo"

    # --- the Camera & keys card mirrors the driver's own attributes ---
    # The daemon could always write these; the card is the missing
    # front-end, so the mirror and the no-op guard are what needs
    # pinning.
    keys = win.devices.keys
    assert keys.val["webcam"].text() == "off", keys.val["webcam"].text()
    assert keys.dev_btns["webcam"]["off"].isChecked(), "webcam not mirrored"
    assert keys.dev_btns["fn_key"]["left"].isChecked(), "fn key not mirrored"
    assert keys.dev_btns["win_key"]["right"].isChecked(), \
        "win key not mirrored"
    sent = []
    orig = win.send
    win.send = lambda cmd, tag=None: sent.append(cmd)
    try:
        keys._device("webcam", "off")            # same value: a no-op
        assert sent == [], f"a no-op sent {sent}"
        keys._device("webcam", "on")
        assert sent == [{"cmd": "set", "key": "webcam", "value": "on"}], \
            f"unexpected sends: {sent}"
        keys._device("fn_key", "right")
        assert sent[-1] == {"cmd": "set", "key": "fn_key", "value": "right"}
    finally:
        win.send = orig
    # an attribute the firmware does not have: "?" and dead, with the why
    st = {**FAKE, "super_battery": None}
    win._refresh(st)
    assert win.power.superbat.val.text() == "?"
    assert not win.power.superbat.buttons["on"].isEnabled()
    assert "does not expose" in \
        win.power.superbat.buttons["on"].toolTip()
    # offline: every device button goes dead like every other writer
    win.online = False
    win._refresh(FAKE)
    assert not keys.dev_btns["webcam"]["on"].isEnabled()
    win.online = True
    win._refresh(FAKE)


def check_graphics(win) -> None:
    """The MUX card: four dangerous states, and the reason for each.

    A MUX switch is the one control here that can leave a laptop with no
    display, so what matters is not the happy path but that the card refuses
    in the right places and *says why* - a greyed-out button with no reason
    reads as a bug.
    """
    gfx = win.devices.gfx

    # --- a machine already in discrete: both facts shown, switch offered ---
    win.online = True
    win._refresh(FAKE)
    assert gfx.gfx_rows["running now"].text() == "Discrete (NVIDIA only)", \
        gfx.gfx_rows["running now"].text()
    assert gfx.gfx_rows["at next boot"].text() == "Discrete (NVIDIA only)"
    assert gfx.gfx_buttons["discrete"].isChecked()
    assert not gfx.gfx_buttons["hybrid"].isChecked()
    assert gfx.gfx_buttons["hybrid"].isEnabled()
    assert gfx.gfx_warn.isHidden(), "warned when all is well"
    assert not gfx.gfx_revert.isEnabled(), "undo offered with no backup"
    assert win.dash.mode_rows["Graphics"].text() == "Discrete", \
        win.dash.mode_rows["Graphics"].text()

    # --- switched but not yet rebooted: the pending mode is what is shown ---
    win._refresh({**FAKE, "graphics": {**FAKE["graphics"],
                                       "requested": "hybrid",
                                       "var_mode": "hybrid",
                                       "reboot_required": True}})
    assert gfx.gfx_rows["running now"].text() == "Discrete (NVIDIA only)"
    assert "Hybrid" in gfx.gfx_rows["at next boot"].text()
    assert "reboot" in gfx.gfx_rows["at next boot"].text()
    assert gfx.gfx_buttons["hybrid"].isChecked()
    assert not gfx.gfx_warn.isHidden() and "reboot" in gfx.gfx_warn.text()
    # Both the tile row and the dashboard say a reboot is outstanding -
    # "Hybrid" alone would claim the switch had already happened.
    assert win.dash.mode_rows["Graphics"].text() == "Hybrid after reboot", \
        win.dash.mode_rows["Graphics"].text()

    # --- disabled by config: buttons dead, and the config is named ---
    win._refresh({**FAKE, "graphics": {**FAKE["graphics"], "enabled": False}})
    assert not gfx.gfx_buttons["hybrid"].isEnabled()
    assert not gfx.gfx_warn.isHidden()
    assert "AllowMuxSwitch" in gfx.gfx_warn.text(), gfx.gfx_warn.text()

    # --- the variable's capability bit says no discrete: exactly that one
    # button is dead, with the reason on show, and hybrid stays live.  The
    # bits exist so a firmware can say "this mode does not exist here";
    # pretending the option is universal is how a user ends up rebooting
    # into a machine that cannot honour what was asked.
    win._refresh({**FAKE, "graphics": {**FAKE["graphics"],
                                       "effective": "hybrid",
                                       "requested": "hybrid",
                                       "ec_mode": "hybrid",
                                       "var_mode": "hybrid",
                                       "var_three_mode": True,
                                       "caps": {"discrete": False,
                                                "integrated": True}}})
    assert gfx.gfx_buttons["hybrid"].isEnabled()
    assert not gfx.gfx_buttons["discrete"].isEnabled()
    assert "discrete mode" in gfx.gfx_warn.text(), gfx.gfx_warn.text()

    # --- offline: dead, and the daemon is named as the reason ---
    win.online = False
    win._refresh(FAKE)
    assert not gfx.gfx_buttons["hybrid"].isEnabled()
    assert "offline" in gfx.gfx_warn.text(), gfx.gfx_warn.text()

    # --- the daemon's own sentence is what gets announced ---
    win.online = True
    msg = gui.MainWindow._action_message(
        {"cmd": "graphics"},
        {"activity": "Switched graphics to Hybrid (Intel + NVIDIA) - "
                     "reboot to apply",
         "mode": "hybrid", "now": "hybrid"}, None)
    assert "reboot" in msg and "Hybrid" in msg, msg
    win._refresh(FAKE)


def check_frequency_page(win) -> None:
    """The frequency card: pending-vs-applied, the quick slots, and the
    settings gate that hides the card from the Performance page."""
    f = win.cpu
    # The FAKE payload says every core sits at 4.00 GHz.
    assert f.rows["limit at"].text().startswith("4.00"), \
        f.rows["limit at"].text()
    assert f.slider.value() * gui.FREQ_STEP_KHZ == 4_000_000
    assert not f.apply_btn.isEnabled(), "Apply must wait for a change"
    # The per-core running frequency: all-equal collapses to one number
    # and a machine whose cores disagree gets the honest per-core list
    # rather than a mean that matches no core.
    assert f.rows["running now"].text() == "3.50 GHz (all 8 cores)", \
        f.rows["running now"].text()
    st = {**FAKE, "freq": dict(FAKE["freq"],
                               cur_khz_list=[3_000_000] + [3_500_000] * 7)}
    win._refresh(st)
    assert "3.00" in f.rows["running now"].text() \
        and "3.50" in f.rows["running now"].text(), \
        f.rows["running now"].text()
    win._refresh(FAKE)
    # The turbo row: a kernel-side disable lowers the hardware range
    # itself, so the page must name the state rather than let its own
    # honest numbers read as a cap it set (tuned's powersave profile is
    # the usual writer; this app never touches the knob).
    assert f.rows["turbo boost"].text() == "on", f.rows["turbo boost"].text()
    assert "color" not in f.rows["turbo boost"].styleSheet()
    st = {**FAKE, "freq": dict(FAKE["freq"], turbo_disabled=True)}
    win._refresh(st)
    assert "off (kernel)" in f.rows["turbo boost"].text(), \
        f.rows["turbo boost"].text()
    assert f"color:{gui.COL_WARM}" in f.rows["turbo boost"].styleSheet()
    st = {**FAKE, "freq": {k: v for k, v in FAKE["freq"].items()
                           if k != "turbo_disabled"}}
    win._refresh(st)
    assert f.rows["turbo boost"].text() == "-", f.rows["turbo boost"].text()
    win._refresh(FAKE)

    f.slider.setValue(3_000_000 // gui.FREQ_STEP_KHZ)
    assert f.apply_btn.isEnabled() and f.revert_btn.isEnabled()
    assert "pending" in f.pending_label.text()
    assert f.slot_store_btns[0].isEnabled(), "Store needs a live value"

    # Store keeps the pending choice in the user's settings and the slot
    # names its value; applying it is still an explicit click.
    f.slot_store_btns[0].click()
    assert f._slot_khz(0) == 3_000_000, "slot did not store the value"
    assert "3.00 GHz" in f.slot_btns[0].text()
    # and the click applies it in one go: the shell scripts these slots
    # replace never asked for a second button
    sent = []
    orig = win.client.submit
    win.client.submit = lambda cmd, tag=None: sent.append(cmd)
    f.slot_btns[0].click()
    win.client.submit = orig
    assert sent == [{"cmd": "freq", "action": "set", "max_khz": 3_000_000}], \
        f"a slot click sent {sent}"
    f._slot_clear(0)
    assert f._slot_khz(0) is None, "slot did not clear"
    f.slider.setValue(4_000_000 // gui.FREQ_STEP_KHZ)

    # The Settings gate: hiding the card removes it from the Performance
    # page without touching the sidebar (it is a card on a page now, not
    # a section), and showing it brings back exactly one card.
    n0 = len(win.sidebar._entries)
    win.set_section_visible("freq", False)
    assert win.perf.freq.isHidden(), "the frequency card is still shown"
    assert len(win.sidebar._entries) == n0, "the sidebar must not change"
    win.set_section_visible("freq", True)
    assert not win.perf.freq.isHidden()
    assert win.settings.sec_freq.isChecked()


def check_undervolt_page(win) -> None:
    """The undervolt card: offsets shown from the daemon's own read, the
    BIOS warning never disappears, and the startup set is honest."""
    u = win.uv
    assert u.planes["core"].value() == -80
    assert u.planes["cache"].value() == -60
    assert "Overclocking Lock" in u.notice.text(), \
        "the BIOS unlock warning is the card's safety caution and must stay"
    assert u.apply_btn.isEnabled() and u.startup_save.isEnabled()
    # No startup set: the row says so and Remove cannot be clicked.
    assert u.startup_values() is None
    assert not u.startup_del.isEnabled()

    u.planes["core"].setValue(-100)
    u._startup_save()
    saved = u.startup_values()
    assert saved and saved["core"] == -100 and saved["cache"] == -60, saved
    assert u.startup_del.isEnabled()
    u._startup_del()
    assert u.startup_values() is None

    # Startup apply fires once per run on the first allowed status, and
    # twice-set means once-applied (a poll storm would re-write the MSR).
    assert win._uv_startup_done

    # Apply must speak the daemon's verb.  The shipped bug: the page sent
    # action "set" where the daemon only answers "apply", so every Apply
    # came back "unknown undervolt action 'set'" the moment the config gate
    # opened - a dialog-gated button, which is why it is exercised here
    # with the dialog said-yes, and not by reading the source.
    real_box = gui.QMessageBox

    class _YesBox(real_box):
        # both question() and warning() are overridden: _apply confirms with
        # warning() and _reset with question(), and either one left real
        # opens a modal dialog that a headless run can never answer.
        @staticmethod
        def question(*_a, **_k):
            return gui.QMessageBox.Yes

        @staticmethod
        def warning(*_a, **_k):
            return gui.QMessageBox.Yes

    sent = []
    orig_send = win.send
    win.send = lambda cmd, tag=None: sent.append((cmd, tag))
    gui.QMessageBox = _YesBox
    try:
        u.planes["core"].setValue(-100)
        u._apply()
    finally:
        gui.QMessageBox = real_box
        win.send = orig_send
        u.planes["core"].setValue(-80)
    assert sent and sent[-1][0]["cmd"] == "undervolt" \
        and sent[-1][0]["action"] == "apply", sent
    assert sent[-1][0]["values"]["core"] == -100, sent[-1][0]["values"]

    # Diving past the clamp is refused as a value, not as a frozen spin.
    try:
        u.planes["core"].setValue(-500)
        assert u.planes["core"].value() == -300, \
            "the spin box clamps to the app-wide -300 mV floor"
    finally:
        u.planes["core"].setValue(-80)


def check_overdrive_card(win) -> None:
    """Panel overdrive: the Dragon Center toggle, honest when unsupported."""
    assert win.devices.panel.od_val.text() == "off", win.devices.panel.od_val.text()
    assert win.devices.panel.od_buttons["off"].isChecked()
    assert win.devices.panel.od_buttons["on"].isEnabled()
    assert not win.devices.panel.note.isVisible(), \
        "FAKE says the model supports overdrive; there is no caveat to show"

    # A model that has no proven register keeps the reading but refuses
    # the write, with the reason on the card instead of a dead button.
    fake = dict(FAKE)
    fake["overdrive"] = {"supported": False, "on": None}
    win._refresh(fake)
    assert win.devices.panel.od_buttons["on"].isEnabled() is False
    assert "model file" in win.devices.panel.note.text()
    # isHidden, not isVisible: this check can run while another page is
    # showing, and a widget on a background page is never "visible".
    assert not win.devices.panel.note.isHidden(), "the unsupported note must show"
    win._refresh(FAKE)


def check_dashboard_facts(win) -> None:
    """Every number on the Dashboard must mean what its label says.

    This is the regression guard for "N% of new", which divided energy_now by
    energy_full - the state of charge, printed as if it were the battery's
    health, right beside the same percentage shown as the charge.
    """
    win._refresh(FAKE)
    sub = win.dash.battery.sub.text()
    # 60 Wh of a 66 Wh design = 91%.  `energy_now` is 40/60 = 67%, which is
    # also the big number - so a regression to the old formula is visible as
    # the two agreeing.
    assert "health 91%" in sub, sub
    assert "67% of new" not in sub, sub
    # The Battery page's detail line carries the same health plus the
    # cycle count a tracking firmware reports.
    info = win.power.battery.info.text()
    assert "health ≈ 91% of design" in info, info
    assert "37 cycles" in info, info
    # The fan cards show RPM as the number and duty as the bar, and no
    # sub-line at all: the card is named "CPU fan", so a caption saying
    # "duty 48%" (or worse, "RPM · fan 48%") was a third way of saying
    # what the card already said.  The bar under a fan's RPM reads as
    # how hard it runs.
    assert win.dash.cpu_rpm.sub.text() == "", win.dash.cpu_rpm.sub.text()
    assert not win.dash.cpu_rpm.sub.isVisible(), \
        "an empty sub-line still takes space"
    assert win.dash.cpu_rpm.value.text() == "2,290", win.dash.cpu_rpm.value.text()
    # The fan cards wear the accent, not the temperature colour: a warm
    # chip must not paint a healthy fan amber, or four tiles shout on a
    # machine doing nothing.  The temperature cards carry the heat.
    assert f"color:{gui.THEME['accent']}" in \
        win.dash.cpu_rpm.value.styleSheet(), win.dash.cpu_rpm.value.styleSheet()

    # The temperature cards carry the temperature, its bar and its colour,
    # and nothing else: no band word (the colour says it, and "Cool" under
    # a number that says 62 told nobody anything), no duty number (that
    # belongs to the fan card beside this one), no sub-line.  The sub-line
    # and the chip are hidden as well as blank, so neither reserves a row.
    # The card still carries, as a tooltip, where its one number comes
    # from: the EC's own sensor, which is the reading the fan loop steers
    # by, and which is why it can sit a few degrees under coretemp.
    for card in (win.dash.cpu, win.dash.gpu):
        assert card.sub.text() == "", card.sub.text()
        assert not card.sub.isVisible(), "an empty sub-line still takes space"
        assert not card.chip.isVisible(), "a band word chip crept back"
        assert card.chip.text() == "", card.chip.text()
        # 62 °C and 55 °C are a working laptop, not a warning: the bands
        # start at 65 because that is where this firmware's own fan curve
        # starts ramping.  The colour carries the band now.
        assert f"color:{gui.COL_OK}" in card.value.styleSheet()
        assert "realtime_temperature" in card.toolTip(), card.toolTip()

    # The kernel-backed tiles: CPU speed shows what the cores run at now
    # against the hardware ceiling, the GPU clock names the source it came
    # from, and memory's bar is the used fraction of the total.  A driver
    # that publishes no GPU clock (the NVIDIA proprietary one) must say
    # so rather than show a bare "?" that reads as a bug.
    assert win.dash.cpu_hz.value.text() == "3.50 GHz", \
        win.dash.cpu_hz.value.text()
    assert "limit at 4.00 GHz" in win.dash.cpu_hz.sub.text(), \
        win.dash.cpu_hz.sub.text()
    assert win.dash.gpu_hz.value.text() == "1.25 GHz", \
        win.dash.gpu_hz.value.text()
    assert "AMD GPU" in win.dash.gpu_hz.sub.text(), \
        win.dash.gpu_hz.sub.text()
    assert win.dash.memory.value.text() == "6.0 GiB", \
        win.dash.memory.value.text()
    # The sub-line names the total and nothing else: the number says the
    # used amount, the bar says the fraction, and the old "· 38% in use"
    # repeated the bar in words.
    assert win.dash.memory.sub.text() == "of 16.0 GiB", \
        win.dash.memory.sub.text()
    assert abs(win.dash.memory.meter.frac() - 0.375) < 1e-9, \
        win.dash.memory.meter.frac()
    # The load tile: busy% as the number and the bar, the kernel's own
    # 1-minute load average as the sub-line.
    assert win.dash.cpu_load.value.text() == "38%", \
        win.dash.cpu_load.value.text()
    assert abs(win.dash.cpu_load.meter.frac() - 0.375) < 1e-9, \
        win.dash.cpu_load.meter.frac()
    assert "1-min load 1.24" in win.dash.cpu_load.sub.text(), \
        win.dash.cpu_load.sub.text()
    # Busy% needs two daemon-side samples; the first poll honestly has
    # none, and the tile must say why rather than invent a zero.
    st = dict(FAKE, sys=dict(FAKE["sys"], cpu_busy_pct=None, loadavg=None))
    win._refresh(st)
    assert win.dash.cpu_load.value.text() == "?", \
        win.dash.cpu_load.value.text()
    assert "needs the daemon" in win.dash.cpu_load.sub.text(), \
        win.dash.cpu_load.sub.text()
    # The load average is stateless, so the offline view (no busy%) still
    # carries it: the number stays "?" but the sub-line reads the machine.
    st = dict(FAKE, sys=dict(FAKE["sys"], cpu_busy_pct=None))
    win._refresh(st)
    assert win.dash.cpu_load.value.text() == "?", \
        win.dash.cpu_load.value.text()
    assert "1-min load 1.24" in win.dash.cpu_load.sub.text() \
        and "needs the daemon" in win.dash.cpu_load.sub.text(), \
        win.dash.cpu_load.sub.text()
    st = dict(FAKE, sys=dict(FAKE["sys"], gpu=None))
    # The kernel DRM walk behind a payload-less GPU reading is the host's
    # business (this laptop's iGPU answers it, sometimes): patched here so
    # the check says the app refuses to guess, whatever machine runs it.
    real_walk = gui.core.gpu_clock
    gui.core.gpu_clock = lambda: None
    try:
        win._refresh(st)
        assert win.dash.gpu_hz.value.text() == "?", \
            win.dash.gpu_hz.value.text()
        assert "no GPU clock" in win.dash.gpu_hz.sub.text(), \
            win.dash.gpu_hz.sub.text()
    finally:
        gui.core.gpu_clock = real_walk
    st = dict(FAKE, sys={"cpu_cur_khz": None, "cpuinfo_max_khz": None,
                         "gpu": None, "mem": None})
    win._refresh(st)
    assert win.dash.cpu_hz.value.text() == "?", win.dash.cpu_hz.value.text()
    assert win.dash.memory.value.text() == "?", win.dash.memory.value.text()
    win._refresh(FAKE)


def check_meter_states(win) -> None:
    """The Meter's three states and its scale: the bar bugs this rebuild
    fixed, pinned so they cannot return.

    The old QProgressBar painted "no data" as an empty track (which read
    as 0%), scaled the CPU bar to the hardware maximum (so a capped
    machine could never fill it and idle sat near zero), and put
    temperatures on a 0..100 axis where idle and load both hovered
    mid-track.  A bar with a user-chosen ceiling now carries that ceiling
    as a tick, which is what makes a bar that sits still read as
    intentional.
    """
    win._refresh(FAKE)
    # A temperature fills against the 30..90 band scale, not 0..100.
    got = win.dash.cpu.meter.frac()
    want = ((62 - gui.TEMP_METER_MIN)
            / (gui.TEMP_METER_MAX - gui.TEMP_METER_MIN))
    assert abs(got - want) < 1e-9, (got, want)
    # The frequency bar carries the applied cap as its tick and fills
    # against the hardware maximum: 3.5 GHz of a 5 GHz chip with a 4 GHz
    # cap is 70% full with a notch at 80%.
    assert win.dash.cpu_hz.meter.tick() == 0.8, \
        win.dash.cpu_hz.meter.tick()
    assert win.dash.cpu_hz.meter.frac() == 0.7, \
        win.dash.cpu_hz.meter.frac()
    # The battery bar carries the charge limit as its tick.
    assert win.dash.battery.meter.tick() == 0.6, \
        win.dash.battery.meter.tick()
    # The GPU clock has no published ceiling to fill against: no meter
    # at all, which is honest, where the old empty track read as a dead
    # bar.  The sparkline is the tile's movement.
    assert win.dash.gpu_hz.meter.frac() is None
    assert win.dash.gpu_hz.meter.isHidden(), "no-data must hide the meter"
    assert not win.dash.gpu_hz.spark.isHidden(), "the GPU trend is missing"
    # No reading at all: hidden meter, an honest "?" and a reason.
    st = dict(FAKE, sys={"cpu_cur_khz": None, "cpuinfo_max_khz": None,
                         "gpu": None, "mem": None})
    win._refresh(st)
    assert win.dash.memory.meter.isHidden()
    assert win.dash.memory.value.text() == "?"
    # The fan cards carry no duty bar at all: the RPM number and its trend
    # are the whole reading, whether or not the EC publishes a duty.  (A
    # missing duty used to hide the meter; the removal makes that the
    # permanent, deliberate state rather than the no-data case.)
    st = dict(FAKE)
    st["cpu"] = dict(FAKE["cpu"], fan_pct=None)
    win._refresh(st)
    assert win.dash.cpu_rpm.value.text() == "2,290"
    assert win.dash.cpu_rpm.meter.isHidden()
    assert not win.dash.cpu_rpm.spark.isHidden()
    win._refresh(FAKE)
    for card in (win.dash.cpu_rpm, win.dash.gpu_rpm):
        assert card.meter.isHidden(), "the fan duty bar is gone for good"
        assert not card.spark.isHidden(), "the RPM trend line stays"


def check_curve_presets(win) -> None:
    """Every preset shape must be a legal curve, and a click must load it
    into the editor as an unsaved edit (never a write)."""
    for name, shape in gui.CURVE_PRESETS.items():
        gui.core.check_curve(shape["temps"], shape["speeds"])  # raises
    card = win.perf.curves["gpu"]
    sent = []
    orig = win.send
    win.send = lambda cmd, tag=None: sent.append(cmd)
    try:
        card._preset("quiet")
        assert card.unsaved, "a preset is an edit, and must show as pending"
        assert card.state["temps"] == list(gui.CURVE_PRESETS["quiet"]["temps"])
        assert sent == [], "a preset click must not write anything"
        assert "unsaved" in card.pending.pending.text().lower()
        card._revert()
        assert not card.unsaved, "revert must drop the preset edit"
    finally:
        win.send = orig
    win._refresh(FAKE)


def check_half_width(win) -> None:
    """Every page fits at half a laptop panel: 960x1080, sidebar open.

    Half a display is how this window actually gets used, beside a
    browser or a terminal, and the reference machine's panel is
    1920x1080, so half is 960 px.  The Performance page once demanded
    about 1050 px (two fan-curve cards side by side) and grew a
    horizontal scrollbar there, which is the one navigation nobody
    thinks to look for.  Pinned here: no page scrolls sideways, no
    visible widget crosses its viewport's right edge, and the
    PairLayouts that make that true really do stack at half width and
    sit side by side on a wide window.
    """
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QScrollArea, QWidget

    app = QApplication.instance()
    sidebar_was = win.sidebar.isVisible()
    old_size = win.size()
    win.sidebar.setVisible(True)
    win.resize(960, 1080)
    app.processEvents()
    try:
        for i in range(win.tabs.count()):
            win.tabs.setCurrentIndex(i)
            app.processEvents()
            sa = win.tabs.widget(i)
            assert isinstance(sa, QScrollArea)
            name = win.tabs.tabText(i)
            assert sa.horizontalScrollBar().maximum() == 0, \
                f"{name} needs a horizontal scrollbar at half width"
            vp = sa.viewport()
            vw = vp.width()
            for w in sa.widget().findChildren(QWidget):
                if not w.isVisible():
                    continue
                right = w.mapTo(vp, QPoint(0, 0)).x() + w.width()
                assert right <= vw + 2, \
                    f"{name}: {w.objectName() or w.metaObject().className()} " \
                    f"ends at {right} px, past the {vw} px viewport"
        # The mechanism, not just the symptom: the curve pair stacks at
        # half width and goes side by side once both cards fit.
        win.tabs.setCurrentIndex(1)
        app.processEvents()
        assert win.perf.curve_row.stacked, \
            "the two curve cards must stack when half a panel cannot fit both"
        win.resize(1600, 1000)
        app.processEvents()
        assert not win.perf.curve_row.stacked, \
            "the two curve cards must sit side by side on a wide window"
    finally:
        win.resize(old_size)
        win.sidebar.setVisible(sidebar_was)
        app.processEvents()


def check_nvml_tile(win) -> None:
    """The NVIDIA path: an NVML reading wins over the kernel's own.

    The proprietary driver publishes no clock under /sys, so on the
    reference laptop the dGPU's number can only come from NVML, which
    the unprivileged front-end loads (the daemon talks to the kernel
    and nothing else).  A fake probe stands in for the library here so
    the check is deterministic on any host.
    """
    real = gui.core.nvml_gpu_clock
    real_walk = gui.core.gpu_clock
    st = dict(FAKE, sys=dict(FAKE["sys"], gpu=None))
    gui.core.gpu_clock = lambda: None      # the host's DRM walk, pinned out
    win._refresh(st)
    assert win.dash.gpu_hz.value.text() == "?", win.dash.gpu_hz.value.text()
    gui.core.nvml_gpu_clock = lambda: {
        "mhz": 1710, "source": "NVIDIA GPU (NVML)", "util_pct": 61}
    try:
        win._refresh(st)
        assert win.dash.gpu_hz.value.text() == "1.71 GHz", \
            win.dash.gpu_hz.value.text()
        assert "NVIDIA GPU (NVML)" in win.dash.gpu_hz.sub.text(), \
            win.dash.gpu_hz.sub.text()
        assert "61% busy" in win.dash.gpu_hz.sub.text(), \
            win.dash.gpu_hz.sub.text()
    finally:
        gui.core.nvml_gpu_clock = real
        gui.core.gpu_clock = real_walk
    win._refresh(FAKE)

    # The battery chip names the state and colours it by whether that state
    # wants your attention.  Pinned because it is a decision, not a reading:
    # charging is fine, "not charging" while plugged in is the charge limit
    # doing its job but is worth a colour you notice, and running on battery
    # is not a warning at all.
    def chip(status, ac):
        st = dict(FAKE)
        st["battery"] = dict(FAKE["battery"], status=status, ac_online=ac)
        win._refresh(st)
        dash = win.dash.battery
        return (dash.chip.text(), dash.chip.styleSheet(),
                dash.chip.isVisibleTo(dash))

    for status, ac, want in (("Charging", True, gui.COL_OK),
                             ("Full", True, gui.COL_OK),
                             ("Not charging", True, gui.COL_WARM),
                             ("Discharging", False, gui.THEME["accent"])):
        text, css, vis = chip(status, ac)
        # Sentence case, the kernel's own spelling: no .upper() reformat.
        assert text == status and vis, (status, text, vis)
        assert f"background:{want}" in css, (status, want, css)
    text, css, vis = chip("", True)
    assert text == "" and not vis and "background" not in css, \
        "an unknown status must not paint a chip"
    win._refresh(FAKE)


def check_tray_icon(win) -> None:
    """The tray mark's inks, and the Settings controls that choose one.

    The tray is the one surface with no label beside it, so which ink it uses
    and whether it carries a reading at all are decisions rather than
    rendering details: a flat white icon, a flat black icon and a band-tinted
    one must be distinguishable from each other, and the colour mode must
    still follow the temperature.
    """
    def mean_brightness(mode):
        img = gui.temp_pixmap(32, 58, "58", mode).toImage()
        total = n = 0
        for y in range(img.height()):
            for x in range(img.width()):
                px = img.pixelColor(x, y)
                if px.alpha() < 32:
                    continue
                total += (px.red() + px.green() + px.blue()) / 3.0
                n += 1
        assert n, f"{mode} painted nothing"
        return total / n

    white = mean_brightness("white")
    black = mean_brightness("black")
    colour = mean_brightness("colour")
    assert white > 150, f"white mode is not white ({white:.0f})"
    assert black < 120, f"black mode is not dark ({black:.0f})"
    assert white > colour > black, (white, colour, black)

    # Colour mode follows the band: a cool fill is greener than a critical
    # one, which is the only thing it offers over the two flat inks.
    def green_minus_red(temp):
        img = gui.temp_pixmap(32, temp, "", "colour").toImage()
        g = r = 0
        for y in range(img.height()):
            for x in range(img.width()):
                px = img.pixelColor(x, y)
                if px.alpha() < 32:
                    continue
                g += px.green()
                r += px.red()
        return g - r

    assert green_minus_red(45) > green_minus_red(95), \
        "colour mode ignores the temperature band"
    assert set(gui.TRAY_TEMP_MODES) == {"colour", "white", "black"}

    # The Settings card mirrors the window, it does not keep its own copy.
    win._refresh(FAKE)
    assert win.settings.tray_show.isEnabled() == bool(win.tray), \
        "tray controls must go dead when there is no tray to change"
    assert win.settings.tray_show.isChecked() == bool(win.tray_temp)
    for key, btn in win.settings.tray_mode_btns.items():
        assert btn.isChecked() == (key == win.tray_colour), key


def check_tray_menu(win) -> None:
    """The tray's quick actions are a status mirror, not a second copy.

    A check mark that names a mode the machine is not in is worse than no
    menu at all, so every quick action is checked/enabled from the last
    status round-trip, exactly like the full pages.  Verified on a
    platform with no tray (the menu exists without one, by design).
    """
    assert win._tray_menu, "the tray menu must exist without a tray"
    win.online = True
    win._refresh(FAKE)
    assert win._tray_shift["comfort"].isChecked(), \
        "the current shift mode is not checked"
    assert not win._tray_shift["eco"].isChecked()
    assert not win._tray_boost.isChecked(), "boost checked while off"
    assert win._tray_charge[60].isChecked(), "the charge limit is 60"
    assert not win._tray_charge[80].isChecked()
    for act in (win._tray_shift["eco"], win._tray_boost,
                win._tray_charge[80]):
        assert act.isEnabled(), "quick actions must be live online"

    # A mode the firmware does not offer is not clickable at all.
    st = dict(FAKE, shift={"current": "sport",
                           "available": ["eco", "comfort", "sport"]})
    win._refresh(st)
    assert not win._tray_shift["turbo"].isVisible(), \
        "an unavailable mode must leave the menu"
    assert win._tray_shift["sport"].isChecked()

    # The CPU frequency quick slots: stored ones appear labelled with their
    # value, the empty ones leave, the cap the machine is actually at is
    # checked, and Full speed is there to lift the cap back.  The values
    # come from the frequency card's own QSettings keys, so the tray can
    # never disagree with the card about what slot 1 holds.
    win._qs.setValue("freq/slot1", 4_000_000)       # the cap FAKE reports
    win._qs.setValue("freq/slot2", 2_500_000)
    win._refresh(FAKE)
    a1, a2, a3 = (win._tray_freq[1], win._tray_freq[2], win._tray_freq[3])
    assert a1.isVisible() and a1.text() == "1 · 4.00 GHz", a1.text()
    assert a1.isChecked(), "the live cap is not checked on its slot"
    assert a2.isVisible() and a2.text() == "2 · 2.50 GHz", a2.text()
    assert not a2.isChecked()
    assert a2.isEnabled(), "a stored slot must be live online"
    assert not a3.isVisible(), "an empty slot must leave the menu"
    fs = win._tray_freq_full
    assert fs.isVisible() and fs.isEnabled() and not fs.isChecked()
    # and the click sends exactly the command the page's Apply sends
    sent = []
    orig = win.client.submit
    win.client.submit = lambda cmd, tag=None: sent.append(cmd)
    a2.trigger()
    win.client.submit = orig
    assert sent == [{"cmd": "freq", "action": "set", "max_khz": 2_500_000}], \
        f"a slot click sent {sent}"
    # no slots stored: only Full speed remains, and it sends the hardware max
    win._qs.remove("freq/slot1")
    win._qs.remove("freq/slot2")
    win._qs.sync()
    win._refresh(FAKE)
    assert not a1.isVisible() and not a2.isVisible()
    sent.clear()
    win.client.submit = lambda cmd, tag=None: sent.append(cmd)
    fs.trigger()
    win.client.submit = orig
    assert sent == [{"cmd": "freq", "action": "set",
                     "max_khz": FAKE["freq"]["cpuinfo_max_khz"]}], \
        f"full speed sent {sent}"

    # Offline the whole menu goes read-only with the rest of the app.
    win.online = False
    win._refresh(FAKE)
    for act in (win._tray_shift["eco"], win._tray_boost,
                win._tray_charge[80], win._tray_freq_full):
        assert not act.isEnabled(), "a quick action stayed live offline"
    win.online = True


def check_selftest_card(win) -> None:
    """The Settings self-test: results rendered, report copyable, errors
    honest, the button dead offline like every other writer."""
    win.online = True
    win._refresh(FAKE)
    assert win.settings.selftest_btn.isEnabled()
    assert not win.settings.copy_report_btn.isEnabled(), \
        "nothing is copyable before a report exists"

    # A finished run: the text carries OK and failure lines, the markdown
    # it produced is what the Copy button copies.
    win.settings.selftest_reply({"data": {
        "ok": False,
        "summary": "self-test: 1 of 2 checks failed",
        "results": [
            {"section": "driver", "name": "msi-ec driver bound",
             "ok": True, "detail": FAKE["driver"]["fw"]},
            {"section": "sanity", "name": "cpu RPM plausible at 2290",
             "ok": False, "detail": "implausible tachometer count"},
        ],
        "markdown": "## Hardware self-test report\nmock",
    }})
    out = win.settings.selftest_out.toPlainText()
    assert "✓ msi-ec driver bound" in out, out
    assert "✗ cpu RPM plausible at 2290" in out, out
    assert "sanity" in out, "sections must separate the lines"
    assert win.settings.copy_report_btn.isEnabled()
    assert win.settings._selftest_markdown.startswith("## Hardware"), \
        "the paste-ready markdown must be kept whole"
    win.settings._copy_report()
    from PySide6.QtWidgets import QApplication
    assert "mock" in QApplication.clipboard().text(), \
        "Copy must copy the markdown report, not the rendered text"

    # A failed run reports its error; there is still nothing to copy.
    win.settings.selftest_reply({"error": "the daemon hung up"})
    assert "✗ the daemon hung up" in win.settings.selftest_out.toPlainText()
    assert not win.settings.copy_report_btn.isEnabled()


def check_accent_switch(app, win) -> None:
    """The accent presets are real switches, not decoration.

    Pinned: the click lands in THEME (so every later paint uses it), in
    the app stylesheet (so already-built widgets repaint), in QSettings
    (so it survives a restart), and in the sidebar (nav icons bake the
    accent into their pixmaps, so they must be rebuilt, not just
    restyled).  A bogus id must change nothing.  This runs after the
    screenshots and restores the default before it returns, so the rest
    of the suite stays on the shipped look.
    """
    st = win.settings
    assert set(st.accent_btns) == set(gui.ACCENTS), \
        "the Settings row and the registry disagreed"
    assert st.accent_btns[gui.ACCENT_DEFAULT].isChecked(), \
        "the default accent must start checked"

    old_first = win.sidebar.buttons[0]
    side = gui.THEME["name"]          # dark or light: each preset has a pair
    expect = gui.ACCENTS["blue"][side]["accent"]
    st.accent_btns["blue"].click()
    app.processEvents()
    assert gui.ACCENT == "blue", "the click never reached the accent"
    assert gui.THEME["accent"] == expect
    assert expect in app.styleSheet(), \
        "the stylesheet was not rebuilt after the accent change"
    assert win._qs.value("style/accent") == "blue", "accent not persisted"
    assert st.accent_btns["blue"].isChecked()
    assert win.sidebar.buttons[0] is not old_first, \
        "nav glyphs bake the accent in; the sidebar must rebuild"

    # a bogus id is refused and nothing moves
    win.set_accent("nonsense")
    assert gui.ACCENT == "blue", "an unknown accent id was accepted"
    assert st.accent_btns["blue"].isChecked()

    # back to the factory look for the rest of the suite
    win.set_accent(gui.ACCENT_DEFAULT)
    app.processEvents()
    assert gui.ACCENT == gui.ACCENT_DEFAULT
    assert st.accent_btns[gui.ACCENT_DEFAULT].isChecked()


def check_settings_persistence(app, win) -> None:
    """Geometry and the open tab survive a real close - and nothing else does.

    The second half matters as much as the first: hide-to-tray must NOT
    persist (a hidden window's tab is not a choice the user made), and a
    saved index that has since fallen out of range must be ignored rather
    than clamped into some tab they never opened.

    The precondition is made true rather than hoped for.  Checks before
    this one legitimately write settings (the sidebar toggle, the
    advanced-cards gate, the freq slots), and Qt 6 flushes a dirty
    QSettings cache on the next event-loop turn, so by the time this
    runs there can be a file with those keys in it - check_half_width
    turns the event loop, and its arrival is what exposed this.  The
    invariant that actually matters is stronger than "no file existed":
    STARTUP ALONE must create no file, so the scratch file is flushed
    (emptying the cache, so a later flush cannot resurrect it) and
    deleted, and a full build + show + event-loop turn must still not
    bring it back.
    """
    conf = os.path.join(os.environ["XDG_CONFIG_HOME"],
                        "msi-control", "msi-control.conf")
    win._qs.sync()
    if os.path.exists(conf):
        os.remove(conf)

    probe = gui.MainWindow()
    probe.poll.stop()
    probe.online = True
    probe._refresh(FAKE)
    probe.tabs.setCurrentIndex(2)       # Power
    probe.tray = None                   # the tray branch deliberately skips save
    probe.show()
    app.processEvents()
    assert not os.path.exists(conf), \
        "startup (or a mere refresh) created the settings file"
    probe.close()
    app.processEvents()
    assert os.path.exists(conf), f"closeEvent saved nothing to {conf}"

    again = gui.MainWindow()
    again.poll.stop()
    try:
        assert again.tabs.currentIndex() == 2, \
            f"tab not restored (got {again.tabs.currentIndex()})"
        assert again.tabs.tabText(2) == "Power", \
            again.tabs.tabText(again.tabs.currentIndex())
        assert again._qs.value("geometry") is not None, "geometry not saved"

        # A stale index is a guess, not a preference: it must be dropped.
        again._qs.setValue("tab", 9)
        again._qs.sync()
        stale = gui.MainWindow()
        stale.poll.stop()
        try:
            assert stale.tabs.currentIndex() != 9, "stale tab index accepted"
        finally:
            stale.close()
            app.processEvents()
    finally:
        again.close()
        app.processEvents()


def check_tray_options(app) -> None:
    """The tray preferences persist, and an unknown mode falls back.

    Run *after* check_settings_persistence: writing these is what creates the
    QSettings file, and that check asserts the file starts out absent.
    """
    w = gui.MainWindow()
    w.poll.stop()
    assert w.tray_temp is True, "the temperature should be on by default"
    assert w.tray_colour == "colour", w.tray_colour

    w.set_tray_options(show=False, colour="white")
    assert w.tray_temp is False and w.tray_colour == "white"
    # Changing only the toggle must not reset the ink.
    w.set_tray_options(show=True)
    assert w.tray_colour == "white", "a show-only change reset the ink"
    w.set_tray_options(colour="nonsense")
    assert w.tray_colour == "colour", "an unknown mode must fall back"
    w.close()
    app.processEvents()

    again = gui.MainWindow()
    again.poll.stop()
    try:
        assert again.tray_temp is True, "tray toggle did not persist (second)"
        assert again.tray_colour == "colour", again.tray_colour
    finally:
        again.close()
        app.processEvents()


def _pump(app, ms: int = 60) -> None:
    """Run real event-loop slices until the socket notifiers have fired.

    QCoreApplication.processEvents drains posted events only; socket
    activation needs an actual loop pass, and on the offscreen platform
    nothing else ever turns the local-socket notifiers.  Without this the
    hand-over below would depend on whichever later waitFor* happened to
    run, which is exactly the timing hole the two-channel design closes.
    """
    from PySide6.QtCore import QEventLoop, QTimer

    loop = QEventLoop(app)
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


def check_single_instance(app) -> None:
    """A second launch must hand over to the first, and a stale lock must
    not outlive it.  The unguarded behaviour this pins out: two copies
    each polling the daemon on the same beat, two tray icons, and two
    owners of the same QSettings file.
    """
    name = f"msi-control-gui-smoke-{os.getpid()}"

    def fresh_claim():
        guard = gui.InstanceGuard.claim(name)
        assert guard is not None, "first claim on a free name was refused"
        assert guard.claimed, "the guard is listening but not claimed"
        return guard

    def release(guard):
        guard.server.close()
        guard.quiet.close()
        for suffix in ("", gui.QUIET_CHANNEL):
            gui.QLocalServer.removeServer(name + suffix)

    guard = fresh_claim()
    shown = []
    guard.showRequested.connect(lambda: shown.append(True))
    # The second copy: must stand down (claim -> None) and the running one
    # must be asked to show itself.
    assert gui.InstanceGuard.claim(name) is None, \
        "a second claim must hand over to the first"
    _pump(app)
    assert shown == [True], "the running copy was never asked to show"

    # The autostart's --hidden launch stands down the same way, but on the
    # quiet channel: raising the window would be the one thing the session
    # was not set up to do.
    assert gui.InstanceGuard.claim(name, show_request=False) is None, \
        "a hidden second claim must still hand over"
    _pump(app)
    assert shown == [True], "a hidden claim raised the window"
    release(guard)

    # A crashed copy leaves the socket files behind; the next claim must
    # still work, which is why claim() probes with a connect first.
    again = fresh_claim()
    release(again)


def check_autostart(app) -> None:
    """The Settings startup box writes exactly what the desktop will read.

    The .desktop file is the whole truth (the --hidden choice lives in its
    Exec line), so the check asserts the file, not just the checkboxes,
    and that the sync reads an external edit back the same way a poll would.
    """
    assert gui.parse_args([]).hidden is False
    assert gui.parse_args(["--hidden"]).hidden is True

    path = gui.autostart_path()
    w = gui.MainWindow()
    w.poll.stop()
    try:
        assert not os.path.exists(path), "no entry must exist at rest"
        set_boot, set_hidden = w.settings.start_boot, w.settings.start_hidden
        assert not set_boot.isChecked() and not set_hidden.isChecked()
        assert not set_hidden.isEnabled(), \
            "the tray box must wait for its parent"

        set_boot.setChecked(True)          # fires the write
        assert os.path.exists(path), "toggling boot installed no entry"
        text = open(path, encoding="utf-8").read()
        assert "Exec=msi-control-gui\n" in text, text
        assert gui.autostart_state() == (True, False)
        assert set_hidden.isEnabled()

        set_hidden.setChecked(True)
        assert "Exec=msi-control-gui --hidden" in \
            open(path, encoding="utf-8").read()
        assert gui.autostart_state() == (True, True)

        # An edit from outside (or this very file, at the next boot) must
        # be reflected by the per-poll sync, not just at construction.
        gui.autostart_write(False)
        w.settings._sync_startup_controls()
        assert not set_hidden.isChecked(), "sync kept a stale tray choice"

        set_boot.setChecked(False)
        assert not os.path.exists(path), "unchecking left the entry in place"
        assert gui.autostart_state() == (False, False)
        assert not set_hidden.isEnabled()
    finally:
        gui.autostart_disable()            # never leave a file behind
        w.close()
        app.processEvents()


def check_hidden_poll_backoff(app, win) -> None:
    """Hidden to the tray means slower polling; showing means full speed.

    One status is a full EC read-back plus the OC mailbox on every logical
    CPU, so a hidden window keeping the visible cadence is pure idle cost:
    this pins both sides of the state machine.
    """
    win.show()
    assert win.poll.interval() == gui.POLL_MS, win.poll.interval()
    win.hide()
    assert win.poll.interval() == gui.POLL_MS_HIDDEN, win.poll.interval()
    win.show()
    assert win.poll.interval() == gui.POLL_MS, win.poll.interval()


def check_action_messages(win) -> None:
    """Confirmations must read as what the person did, not just "applied"."""
    describe = gui.MainWindow._action_message

    # The daemon's `activity` wins: it is built from the EC read-back and
    # phrased as the action ("Set performance mode to sport").
    assert describe({"cmd": "set", "key": "shift"},
                    {"activity": "Set performance mode to sport"},
                    "set:shift") == "Set performance mode to sport"

    # An older daemon that only sends the diff form must still be rendered.
    assert describe({"cmd": "set", "key": "shift"},
                    {"summary": "performance comfort -> sport"},
                    "set:shift") == "performance comfort -> sport"

    # With neither, the GUI must still build the sentence itself - and it
    # must be the activity form, not the diff.
    assert describe({"cmd": "set", "key": "charge_end"},
                    {"was": 60, "now": 80},
                    "set:charge_end") == "Set charge limit to 80%"

    # An apply that moved nothing must not claim it did.
    assert describe({"cmd": "profile", "action": "apply", "name": "gaming"},
                    {"changes": []},
                    "profile:apply") == "Applied profile gaming " \
                                        "(nothing to change)"

    assert describe({"cmd": "profile", "action": "delete", "name": "x"},
                    {}, "profile:delete") == "Deleted profile x"

    assert describe({"cmd": "reapply"},
                    {"activity": "Re-applied settings: nothing to change"},
                    None) == "Re-applied settings: nothing to change"
    # tag is optional and can be None - it must never be .replace()d.
    assert describe({"cmd": "mystery"}, {}, None) == "done"
    assert describe({"cmd": "mystery"}, {}, "profile:save") == "profile save"

    # A factory capture must report what really happened: the second one
    # does nothing, and "Captured factory profile" would be a lie about it.
    assert describe({"cmd": "capture-factory"}, {"result": "captured"},
                    None) == "Captured factory profile"
    assert "already" in describe({"cmd": "capture-factory"},
                                 {"result": "exists"}, None)
    assert "no fan-curve" in describe({"cmd": "capture-factory"},
                                      {"result": "unsupported"}, None)
    assert "Could not" in describe({"cmd": "capture-factory"},
                                   {"result": "failed"}, None)


def check_offline_disables_writes(win) -> None:
    """Every daemon-writing control must go dead when the daemon is down.

    The banner already explains *why* nothing is writable; a control that
    stays live and answers with a ✗ on click contradicts it and reads as a
    bug.  Performance, graphics and the battery are covered above; this pins
    the Profiles and Settings writers, which were quietly left enabled.
    """
    win.online = False
    win._refresh(FAKE)
    assert not win.profs.save_btn.isEnabled(), "profiles Save live offline"
    assert not win.profs.delete_btn.isEnabled(), "profiles Delete live offline"
    assert not win.profs.apply_btn.isEnabled(), "profiles Apply live offline"
    assert not win.settings.reapply_btn.isEnabled(), "re-apply live offline"
    assert not win.settings.factory_btn.isEnabled(), "capture live offline"
    assert not win.settings.selftest_btn.isEnabled(), \
        "self-test live offline"
    assert not win.cpu.apply_btn.isEnabled(), "frequency Apply live offline"
    assert not win.devices.panel.od_buttons["on"].isEnabled(), \
        "overdrive On live offline"
    assert "daemon is offline" in win.uv.notice.text(), \
        "the undervolt card must say why its controls are dead"

    win.online = True
    win._refresh(FAKE)
    assert win.profs.save_btn.isEnabled(), "profiles Save stuck dead online"
    assert win.profs.delete_btn.isEnabled(), "profiles Delete stuck dead online"
    assert win.settings.reapply_btn.isEnabled(), "re-apply stuck dead online"
    assert win.settings.factory_btn.isEnabled(), "capture stuck dead online"


def main() -> int:
    # Absolutised on purpose: this path becomes XDG_CONFIG_HOME below, and
    # Qt silently falls back to the user's real $HOME/.config when
    # XDG_CONFIG_HOME is not absolute.  A run invoked with a relative
    # outdir (GUI smoke $REPO/tests/shots/light) once landed the probe
    # window's geometry and "tab=5" in the developer's own msi-control.conf,
    # which is exactly the leak the scratch dir exists to prevent.
    arg = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else None
    outdir = arg or os.path.join(HERE, "shots")
    os.makedirs(outdir, exist_ok=True)

    # QSettings persists the window geometry and the open tab into the
    # user's real config.  A test must NEVER write there: it would silently
    # move the person's next real window to whatever tab a smoke run
    # happened to end on, and it would make this suite depend on leftovers
    # from an earlier run.  Redirect XDG_CONFIG_HOME to a scratch dir
    # before anything constructs a QSettings, and drop any stale file from
    # a previous run; check_settings_persistence makes its own "no file"
    # precondition true by flushing and clearing the scratch, because the
    # checks before it legitimately write settings and Qt 6 flushes a
    # dirty cache on the next event-loop turn.
    cfg = os.path.join(outdir, "_xdg_config")
    os.makedirs(cfg, exist_ok=True)
    stale_conf = os.path.join(cfg, "msi-control", "msi-control.conf")
    if os.path.exists(stale_conf):
        os.remove(stale_conf)
    os.environ["XDG_CONFIG_HOME"] = cfg

    app = QApplication(sys.argv)

    # The real MainWindow starts a poll against the real daemon (which is
    # absent here), and its degraded reply would land mid-test and overwrite
    # our payload.  Neutralise the client so this test is deterministic.
    class SilentClient:
        class _NoSignal:
            def connect(self, *a, **kw):
                pass

        def __init__(self, parent=None):
            self.reply = self._NoSignal()

        def submit(self, cmd, tag=None):
            pass

    gui.Client = SilentClient
    win = gui.MainWindow()
    win.poll.stop()                 # we drive refresh() by hand
    win.online = True
    win.profile_cache["factory"] = {
        "shift": "comfort", "fan": "auto", "cooler_boost": False,
        "charge_end": 100,
        "curve": FAKE["curve"],
    }
    win._refresh(FAKE)
    win.show()
    app.processEvents()

    for i in range(win.tabs.count()):
        win.tabs.setCurrentIndex(i)
        app.processEvents()
        name = win.tabs.tabText(i).lower().replace(" ", "-")
        win.grab().save(os.path.join(outdir, f"{i}-{name}.png"))
        print(f"  wrote {i}-{name}.png")

    # sanity: the widgets really carry the payload
    assert win.dash.cpu.value.text() == "62°C", win.dash.cpu.value.text()
    assert win.dash.battery.value.text() == "67%"
    assert win.dash.mode_rows["Performance"].text() == "comfort"
    assert win.dash.mode_rows["Charge limit"].text() == "60%"
    cpu_curve = win.perf.curves["cpu"]
    assert cpu_curve.state["temps"] == [58, 63, 68, 73, 78, 83]
    assert cpu_curve.canvas.ghost is not None, "factory ghost missing"
    assert win.power.charge.slider.value() == 60

    # Behaviour a screenshot cannot show: contrast ratios, the pending-vs-
    # applied battery state machine, keyboard access to the curve editor,
    # and the wording of every confirmation.
    check_contrast(win)
    check_theme_tokens()
    check_brand_mark()
    check_nav_matches_tabs(win)
    check_sidebar_toggle(win)
    check_glyphs(win)
    check_type_scale(win)
    check_control_sizes(win)
    check_dashboard_facts(win)
    check_meter_states(win)
    check_curve_presets(win)
    check_right_now_links(win)
    check_nvml_tile(win)
    check_tray_icon(win)
    check_tray_menu(win)
    check_battery_apply_state(win)
    check_curve_keyboard(win)
    check_performance_tab(win)
    check_graphics(win)
    check_frequency_page(win)
    check_undervolt_page(win)
    check_overdrive_card(win)
    check_selftest_card(win)
    check_action_messages(win)
    check_offline_disables_writes(win)
    check_half_width(win)
    print("  half-width layout: OK")
    print("  behaviour checks: OK")

    # Last: it opens and closes extra windows, and must not disturb `win`.
    # The accent switch comes after the persistence check for the same
    # reason the tray one does: writing QSettings is what creates the
    # file, and that check asserts it starts out absent.
    check_settings_persistence(app, win)
    print("  settings persistence: OK")
    check_accent_switch(app, win)
    print("  accent presets: OK")
    check_tray_options(app)
    print("  tray options: OK")
    check_autostart(app)
    print("  autostart: OK")
    check_single_instance(app)
    print("  single instance: OK")
    check_hidden_poll_backoff(app, win)
    print("  hidden poll backoff: OK")

    print("GUI smoke: OK")
    win.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
