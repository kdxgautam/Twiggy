import { useEffect, useId, useRef, useState } from "react";
import { AlertCircle, ShieldCheck, X } from "lucide-react";
import { api, AppApiError } from "../api/client";
import {
  CANONICAL_ALLERGENS,
  SUPPORTED_CITIES,
  type Diet,
  type PreferenceMemory,
  type Profile,
} from "../types/api";

interface ProfileModalProps {
  open: boolean;
  profile: Profile | null;
  preferences?: PreferenceMemory | null;
  onClearPreferences?: () => Promise<void>;
  onClose: () => void;
  onSaved: (updated: Profile) => void;
}

const DIET_OPTIONS: Array<{ value: Diet; label: string }> = [
  { value: "veg", label: "Vegetarian" },
  { value: "jain", label: "Jain" },
  { value: "eggetarian", label: "Eggetarian" },
  { value: "nonveg", label: "Non-vegetarian" },
];

export function ProfileModal({
  open,
  profile,
  preferences = null,
  onClearPreferences,
  onClose,
  onSaved,
}: ProfileModalProps) {
  const dialogRef = useRef<HTMLDialogElement>(null);
  const titleId = useId();
  const cityId = useId();
  const budgetId = useId();
  const addrId = useId();

  const [diet, setDiet] = useState<Diet>("veg");
  const [allergens, setAllergens] = useState<string[]>([]);
  const [city, setCity] = useState("Bengaluru");
  const [budget, setBudget] = useState("");
  const [addressLine, setAddressLine] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [clearingMemory, setClearingMemory] = useState(false);
  const [memoryNotice, setMemoryNotice] = useState<string | null>(null);

  useEffect(() => {
    if (profile && open) {
      setDiet(profile.diet);
      setAllergens([...profile.canonical_allergens]);
      setCity(profile.default_address?.city ?? "Bengaluru");
      setBudget(profile.default_budget_inr ? String(profile.default_budget_inr) : "");
      setAddressLine(profile.default_address?.address_line ?? "");
      setError(null);
      setMemoryNotice(null);
    }
  }, [profile, open]);

  useEffect(() => {
    const dlg = dialogRef.current;
    if (!dlg) return;
    if (open && !dlg.open) {
      dlg.showModal();
    } else if (!open && dlg.open) {
      dlg.close();
    }
  }, [open]);

  function toggleAllergen(item: string) {
    setAllergens((prev) =>
      prev.includes(item) ? prev.filter((a) => a !== item) : [...prev, item],
    );
  }

  async function handleSave(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setError(null);
    setSaving(true);
    try {
      const parsedBudget = budget.trim() ? Number.parseInt(budget, 10) : null;
      const updated = await api.updateProfile({
        diet,
        allergens,
        city,
        default_budget_inr:
          parsedBudget && Number.isFinite(parsedBudget) && parsedBudget > 0
            ? parsedBudget
            : null,
        address_line: addressLine.trim() || null,
      });
      onSaved(updated);
      onClose();
    } catch (err) {
      if (err instanceof AppApiError) {
        setError(err.message);
      } else {
        setError("Could not update profile settings.");
      }
    } finally {
      setSaving(false);
    }
  }

  return (
    <dialog
      ref={dialogRef}
      aria-labelledby={titleId}
      onClose={() => {
        if (dialogRef.current) {
          dialogRef.current.returnValue = "";
        }
        onClose();
      }}
    >
      <div
        style={{
          display: "flex",
          justifyContent: "space-between",
          alignItems: "center",
          paddingBottom: "0.75rem",
          borderBottom: "1px solid var(--border)",
          marginBlockEnd: "0.9rem",
        }}
      >
        <div style={{ display: "flex", alignItems: "center", gap: "0.55rem" }}>
          <span className="brand-icon-sm">
            <ShieldCheck aria-hidden="true" size={16} />
          </span>
          <h1 id={titleId} style={{ fontSize: "1.2rem" }}>
            Profile &amp; Safety Settings
          </h1>
        </div>
        <button
          type="button"
          className="btn btn-icon btn-ghost"
          onClick={onClose}
          aria-label="Close settings"
        >
          <X aria-hidden="true" size={18} />
        </button>
      </div>

      <p className="hint" style={{ marginBlockEnd: "0.9rem" }}>
        Saving changes bumps your profile version and invalidates any active order preview so
        diet and allergen rules are always re-checked.
      </p>

      {error && (
        <div className="banner banner-error" role="alert" style={{ marginBlockEnd: "0.9rem" }}>
          <AlertCircle aria-hidden="true" size={18} />
          <span>{error}</span>
        </div>
      )}

      <form onSubmit={handleSave}>
        <fieldset>
          <legend>Dietary preference</legend>
          <div className="radio-row">
            {DIET_OPTIONS.map((opt) => (
              <label key={opt.value} className="inline-check">
                <input
                  type="radio"
                  name="profile-diet"
                  value={opt.value}
                  checked={diet === opt.value}
                  onChange={() => setDiet(opt.value)}
                />
                <span>{opt.label}</span>
              </label>
            ))}
          </div>
        </fieldset>

        <fieldset>
          <legend>Excluded allergens</legend>
          <div className="checkbox-grid">
            {CANONICAL_ALLERGENS.map((alg) => (
              <label key={alg} className="inline-check">
                <input
                  type="checkbox"
                  name="profile-allergens"
                  value={alg}
                  checked={allergens.includes(alg)}
                  onChange={() => toggleAllergen(alg)}
                />
                <span>{alg.replace("_", " ")}</span>
              </label>
            ))}
          </div>
        </fieldset>

        <div className="field-grid-2">
          <div className="field">
            <label htmlFor={cityId}>City</label>
            <select id={cityId} value={city} onChange={(e) => setCity(e.target.value)}>
              {SUPPORTED_CITIES.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </div>

          <div className="field">
            <label htmlFor={budgetId}>Default soft budget (INR)</label>
            <input
              id={budgetId}
              type="text"
              inputMode="numeric"
              pattern="[0-9]*"
              value={budget}
              onChange={(e) => setBudget(e.target.value.replace(/[^0-9]/g, ""))}
            />
          </div>
        </div>

        <div className="field">
          <label htmlFor={addrId}>Delivery address</label>
          <textarea
            id={addrId}
            rows={2}
            autoComplete="street-address"
            value={addressLine}
            onChange={(e) => setAddressLine(e.target.value)}
          />
        </div>

        <div style={{ display: "flex", gap: "0.6rem", justifyContent: "flex-end" }}>
          <button type="button" className="btn" onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className="btn btn-primary" disabled={saving}>
            {saving ? "Saving…" : "Save changes"}
          </button>
        </div>
      </form>

      <section
        aria-label="Preference memory"
        style={{
          marginBlockStart: "1.2rem",
          paddingBlockStart: "1rem",
          borderBlockStart: "1px solid var(--border)",
          display: "flex",
          flexDirection: "column",
          gap: "0.55rem",
        }}
      >
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.5rem" }}>
          <h2 style={{ fontSize: "0.98rem" }}>Preference Memory</h2>
          {onClearPreferences && preferences?.has_history && (
            <button
              type="button"
              className="btn btn-sm btn-danger"
              disabled={clearingMemory}
              onClick={() => {
                setClearingMemory(true);
                setError(null);
                setMemoryNotice(null);
                void onClearPreferences()
                  .then(() => {
                    setMemoryNotice(
                      "Preference memory cleared. Your past order records remain intact.",
                    );
                  })
                  .catch((err) => {
                    setError(
                      err instanceof AppApiError
                        ? err.message
                        : "Could not clear preference memory.",
                    );
                  })
                  .finally(() => {
                    setClearingMemory(false);
                  });
              }}
            >
              {clearingMemory ? "Clearing…" : "Clear memory"}
            </button>
          )}
        </div>

        <p className="hint">
          Soft ranking signals derived from past non-cancelled orders. Your explicit
          filters, diet, and allergen rules always take priority.
        </p>

        {memoryNotice && (
          <div className="banner banner-warn" role="status">
            <span>{memoryNotice}</span>
          </div>
        )}

        {preferences?.has_history ? (
          <div className="receipt-box">
            <div className="summary-lines nums">
              <span>Favorite restaurant</span>
              <span>
                {preferences.favorite_restaurant
                  ? `${preferences.favorite_restaurant.name} (${preferences.favorite_restaurant.order_count}x)`
                  : "—"}
              </span>
              <span>Favorite cuisine</span>
              <span>{preferences.favorite_cuisine ?? "—"}</span>
              <span>Typical spend</span>
              <span>
                {preferences.typical_spend_inr !== null
                  ? `₹${preferences.typical_spend_inr.toFixed(2)}`
                  : "—"}
              </span>
              <span>Usual order hour (IST)</span>
              <span>
                {preferences.usual_order_hour_ist !== null
                  ? `${String(preferences.usual_order_hour_ist).padStart(2, "0")}:00`
                  : "—"}
              </span>
              <span>Preferred spice level</span>
              <span>
                {preferences.preferred_spice_level !== null
                  ? `${preferences.preferred_spice_level} / 5`
                  : "—"}
              </span>
            </div>
          </div>
        ) : (
          <p className="hint">No active preference memory yet.</p>
        )}
      </section>
    </dialog>
  );
}
