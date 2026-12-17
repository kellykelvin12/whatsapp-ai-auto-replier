"""Regression tests for the WhatsApp conversation-header parser.

The parser is JavaScript that runs in the page, so these tests exercise the
real _HEADER_JS source against reconstructed DOM fixtures. The fixtures are
built from DOM dumps captured from live WhatsApp Web, so they encode the exact
shapes that used to break:

  * "samantha once called" - the avatar renders the initials "SS" as the first
    text in the header, so reading innerText line 1 returned "SS".
  * "TF Tech Solutions"    - a Community, where the only span[title] sits on the
    subgroup switcher ("Announcements"), not on the chat name.

Skipped automatically when no JS engine is installed.
"""

import pytest

from wa_ai_replier.whatsapp_driver import _HEADER_JS

dukpy = pytest.importorskip("dukpy", reason="needs a JS engine (pip install dukpy)")


# Minimal DOM shim: enough for the parser's use of querySelectorAll, childNodes,
# getBoundingClientRect, getComputedStyle, innerText and contains().
DOM_SHIM = r"""
function El(spec) {
  this.tag = spec.tag || 'div';
  this.attrs = spec.attrs || {};
  this.children = (spec.children || []).map(function (c) {
    return typeof c === 'string' ? new Text(c) : new El(c);
  });
  this.rect = spec.rect || {left: 0, top: 0, right: 200, bottom: 40, width: 200, height: 40};
  this.nodeType = 1;
  var self = this;
  this.children.forEach(function (c) { c.parent = self; });
}
function Text(value) { this.nodeType = 3; this.textContent = value; }

Object.defineProperty(El.prototype, 'childNodes', {get: function () { return this.children; }});
El.prototype.getAttribute = function (name) {
  return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null;
};
El.prototype.getBoundingClientRect = function () { return this.rect; };
El.prototype.contains = function (node) {
  if (this === node) return true;
  for (var i = 0; i < this.children.length; i++) {
    var c = this.children[i];
    if (c === node || (c.contains && c.contains(node))) return true;
  }
  return false;
};
El.prototype.descendants = function () {
  var out = [];
  for (var i = 0; i < this.children.length; i++) {
    var c = this.children[i];
    if (c.nodeType === 1) { out.push(c); out = out.concat(c.descendants()); }
  }
  return out;
};
El.prototype.matchesSelector = function (sel) {
  sel = sel.trim();
  var m;
  if (sel === '*') return true;
  if ((m = sel.match(/^(\w+)?\[([\w-]+)=["']([^"']*)["']\]$/))) {
    return (!m[1] || this.tag === m[1]) && this.getAttribute(m[2]) === m[3];
  }
  if ((m = sel.match(/^(\w+)?\[([\w-]+)\]$/))) {
    return (!m[1] || this.tag === m[1]) && this.getAttribute(m[2]) !== null;
  }
  if (/^\w+$/.test(sel)) return this.tag === sel;
  return false;
};
El.prototype.querySelectorAll = function (selector) {
  var parts = selector.split(',');
  var self = this;
  return this.descendants().filter(function (el) {
    for (var i = 0; i < parts.length; i++) {
      if (el.matchesSelector(parts[i])) return true;
    }
    return false;
  });
};
Object.defineProperty(El.prototype, 'innerText', {get: function () {
  var out = [];
  function walk(n) {
    if (n.nodeType === 3) { var t = n.textContent.trim(); if (t) out.push(t); return; }
    for (var i = 0; i < n.children.length; i++) walk(n.children[i]);
  }
  walk(this);
  return out.join('\n');
}});
Object.defineProperty(El.prototype, 'textContent', {get: function () { return this.innerText; }});

var window = {getComputedStyle: function () { return {display: 'block', visibility: 'visible'}; }};
var document = {
  body: null,
  _header: null,
  _footer: null,
  querySelector: function (sel) {
    if (sel === 'footer') return this._footer;
    return null;
  },
  querySelectorAll: function (sel) {
    if (sel === 'header') return this._header ? [this._header] : [];
    return [];
  }
};
"""


def _run(header_spec: dict, footer: bool = True) -> dict:
    """Build the fixture DOM, then run the real headerInfo() against it."""
    import json

    setup = f"""
    {DOM_SHIM}
    var header = new El({json.dumps(header_spec)});
    document._header = header;
    document._footer = {"new El({tag: 'footer', rect: {left: 576, top: 769, right: 1280, bottom: 800, width: 704, height: 31}})" if footer else "null"};
    {_HEADER_JS}
    JSON.stringify(headerInfo());
    """
    return __import__("json").loads(dukpy.evaljs(setup))


AVATAR = {
    "tag": "div",
    "attrs": {"title": "Profile details", "role": "button"},
    "rect": {"left": 590, "top": 12, "right": 645, "bottom": 52, "width": 55, "height": 40},
    "children": ["SS"],
}
HEADER_RECT = {"left": 576, "top": 0, "right": 1280, "bottom": 64, "width": 704, "height": 64}


def test_avatar_initials_are_not_used_as_the_chat_name():
    info = _run(
        {
            "tag": "header",
            "rect": HEADER_RECT,
            "children": [
                AVATAR,
                {"tag": "span", "children": ["samantha once called"]},
                {"tag": "div", "attrs": {"role": "button", "aria-label": "Add to list"}, "children": ["Add to list"]},
            ],
        }
    )
    assert info["title"] == "samantha once called"


def test_community_uses_the_chat_name_not_the_subgroup():
    # The only span[title] is the subgroup switcher; the name has no title attr.
    info = _run(
        {
            "tag": "header",
            "rect": HEADER_RECT,
            "children": [
                {"tag": "div", "attrs": {"title": "Profile details", "role": "button"},
                 "rect": {"left": 590, "top": 12, "right": 645, "bottom": 52, "width": 55, "height": 40},
                 "children": []},
                {"tag": "div", "children": ["TF Tech Solutions"]},
                {"tag": "span", "attrs": {"title": "Announcements"},
                 "rect": {"left": 660, "top": 30, "right": 1077, "bottom": 50, "width": 417, "height": 20},
                 "children": ["Announcements"]},
            ],
        }
    )
    assert info["title"] == "TF Tech Solutions"
    assert "Announcements" in info["subtitle"]


def test_a_chat_genuinely_named_like_its_initials_still_works():
    # Guards the fix: the avatar is excluded by DOM position, not by text match.
    info = _run(
        {
            "tag": "header",
            "rect": HEADER_RECT,
            "children": [AVATAR, {"tag": "span", "children": ["SS"]}],
        }
    )
    assert info["title"] == "SS"


def test_truncated_name_is_upgraded_to_the_full_title_attribute():
    info = _run(
        {
            "tag": "header",
            "rect": HEADER_RECT,
            "children": [
                AVATAR,
                {"tag": "span", "attrs": {"title": "Jonathan Wakabayashi Mwangi"},
                 "children": ["Jonathan Wakabayashi M…"]},
            ],
        }
    )
    assert info["title"] == "Jonathan Wakabayashi Mwangi"


def test_ordinary_one_to_one_header():
    info = _run(
        {
            "tag": "header",
            "rect": HEADER_RECT,
            "children": [
                AVATAR,
                {"tag": "span", "attrs": {"title": "Hughes Kai"}, "children": ["Hughes Kai"]},
                {"tag": "span", "children": ["online"]},
            ],
        }
    )
    assert info["title"] == "Hughes Kai"
    assert "online" not in info["title"]


def test_logo_pane_yields_no_title_rather_than_a_fake_one():
    # Meta AI opens a non-conversation pane; the logo must not pass as a name.
    info = _run(
        {
            "tag": "header",
            "rect": HEADER_RECT,
            "children": [{"tag": "span", "attrs": {"title": "wa-wordmark"}, "children": ["wa-wordmark"]}],
        },
        footer=False,
    )
    assert info["title"] == ""
