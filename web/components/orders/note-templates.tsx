"use client";

import { useEffect, useState } from "react";
import { apiFetch } from "@/lib/api";
import { GIFT_NOTE_MAX_LENGTH } from "@/lib/gift-notes";

export type NoteTemplate = {
  id: number;
  name: string;
  body: string;
  created_at: string;
};

type NoteTemplatesProps = {
  onApply: (body: string) => void;
};

export function NoteTemplates({ onApply }: NoteTemplatesProps) {
  const [templates, setTemplates] = useState<NoteTemplate[]>([]);
  const [selectedId, setSelectedId] = useState("");
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    async function load() {
      try {
        const data = await apiFetch<NoteTemplate[]>("/note-templates", {
          errorMessage: "Unable to load saved notes.",
        });
        if (active) setTemplates(data);
      } catch (loadError) {
        if (active) {
          setError(loadError instanceof Error ? loadError.message : "Unable to load saved notes.");
        }
      }
    }
    void load();
    return () => {
      active = false;
    };
  }, []);

  function apply(id: string) {
    setSelectedId(id);
    const template = templates.find((item) => String(item.id) === id);
    if (template) onApply(template.body.slice(0, GIFT_NOTE_MAX_LENGTH));
  }

  async function remove(id: number) {
    setError(null);
    try {
      await apiFetch(`/note-templates/${id}`, {
        method: "DELETE",
        errorMessage: "Unable to delete note template.",
      });
      setTemplates((prev) => prev.filter((item) => item.id !== id));
      if (selectedId === String(id)) setSelectedId("");
    } catch (deleteError) {
      setError(deleteError instanceof Error ? deleteError.message : "Unable to delete note template.");
    }
  }

  return (
    <div className="mt-2 space-y-2">
      {templates.length > 0 ? (
        <div>
          <label className="block text-sm font-medium text-espresso" htmlFor="saved-note-template">
            Use a saved note
          </label>
          <div className="mt-1.5 flex flex-wrap items-center gap-2">
            <select
              id="saved-note-template"
              className="field-input min-w-[12rem] flex-1"
              value={selectedId}
              onChange={(event) => apply(event.target.value)}
            >
              <option value="">Choose a template…</option>
              {templates.map((template) => (
                <option key={template.id} value={template.id}>
                  {template.name}
                </option>
              ))}
            </select>
            {selectedId ? (
              <button
                type="button"
                className="text-xs text-stone-500 hover:text-rose-700"
                onClick={() => void remove(Number(selectedId))}
              >
                Delete
              </button>
            ) : null}
          </div>
        </div>
      ) : null}

      {error ? <p className="text-xs text-rose-700">{error}</p> : null}
    </div>
  );
}
