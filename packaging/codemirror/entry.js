// The Analyze screen's script editor. Colors come from CSS variables in
// app/web/index.html, so the editor follows whichever theme is selected.
import { basicSetup } from "codemirror";
import { indentWithTab } from "@codemirror/commands";
import { python } from "@codemirror/lang-python";
import { HighlightStyle, indentUnit, syntaxHighlighting } from "@codemirror/language";
import { EditorState, Prec } from "@codemirror/state";
import { EditorView, keymap } from "@codemirror/view";
import { tags as t } from "@lezer/highlight";

const colors = HighlightStyle.define([
  { tag: [t.keyword, t.bool, t.null, t.self], color: "var(--syn-keyword)" },
  { tag: [t.string, t.special(t.string)], color: "var(--syn-string)" },
  { tag: t.comment, color: "var(--syn-comment)", fontStyle: "italic" },
  { tag: t.number, color: "var(--syn-number)" },
  { tag: [t.function(t.variableName), t.function(t.propertyName), t.definition(t.variableName), t.className],
    color: "var(--syn-name)" },
  { tag: t.meta, color: "var(--syn-keyword)" },
]);

const theme = EditorView.theme({
  "&": { height: "100%", backgroundColor: "var(--surface)", color: "var(--ink)", fontSize: "12.5px" },
  "&.cm-focused": { outline: "none" },
  ".cm-scroller": { fontFamily: "var(--font-mono)", lineHeight: "1.55" },
  ".cm-content": { caretColor: "var(--ink)" },
  ".cm-cursor": { borderLeftColor: "var(--ink)" },
  ".cm-gutters": { backgroundColor: "var(--surface-alt)", color: "var(--ink-muted)", border: "none" },
  ".cm-activeLine, .cm-activeLineGutter": { backgroundColor: "color-mix(in srgb, var(--ink) 4%, transparent)" },
  "&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground, .cm-selectionBackground": {
    backgroundColor: "color-mix(in srgb, var(--accent) 22%, transparent)",
  },
  ".cm-panels, .cm-tooltip": { backgroundColor: "var(--surface-alt)", color: "var(--ink)", borderColor: "var(--border)" },
});


export function createEditor({ parent, onChange, onRun }) {
  const extensions = [
    Prec.highest(keymap.of([{ key: "Mod-Enter", run: () => (onRun(), true) }])),
    basicSetup,
    keymap.of([indentWithTab]),
    indentUnit.of("    "),
    python(),
    syntaxHighlighting(colors),
    theme,
    EditorView.contentAttributes.of({ "aria-label": "Analysis script" }),
    EditorView.updateListener.of((update) => {
      if (update.docChanged) {
        onChange(update.state.doc.toString());
      }
    }),
  ];
  const view = new EditorView({ parent, state: EditorState.create({ extensions }) });
  return {
    getValue: () => view.state.doc.toString(),
    // A different script gets a fresh state, so Undo cannot walk back into
    // the previous one.
    setValue(text) {
      if (text === view.state.doc.toString()) return;
      view.setState(EditorState.create({ doc: text, extensions }));
    },
  };
}
