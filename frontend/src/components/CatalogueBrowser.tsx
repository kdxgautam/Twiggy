import { useId, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  AlertCircle,
  Clock,
  Flame,
  Plus,
  RotateCcw,
  Search,
  Star,
} from "lucide-react";
import { api, AppApiError } from "../api/client";
import { getDishId, type DishSummary } from "../types/api";

interface CatalogueBrowserProps {
  onAddToCart: (dishId: string, replaceCart?: boolean) => Promise<void>;
}

const CUISINE_PILLS = [
  "",
  "South Indian",
  "North Indian",
  "Biryani",
  "Chinese",
  "Street Food",
  "Healthy",
  "Seafood",
  "Desserts",
] as const;

function vegMarkClass(vegType: DishSummary["veg_type"]): string {
  if (vegType === "egg") return "veg-mark veg-mark-egg";
  if (vegType === "nonveg") return "veg-mark veg-mark-nonveg";
  return "veg-mark";
}

export function CatalogueBrowser({ onAddToCart }: CatalogueBrowserProps) {
  const [query, setQuery] = useState("");
  const [cuisine, setCuisine] = useState("");
  const [maxPrice, setMaxPrice] = useState("");
  const [maxEta, setMaxEta] = useState("");
  const [spiceMin, setSpiceMin] = useState("");
  const [submitted, setSubmitted] = useState<{
    query?: string;
    cuisine?: string;
    max_price_inr?: number;
    max_eta_minutes?: number;
    spice_min?: number;
  }>({});
  const [actionError, setActionError] = useState<string | null>(null);
  const [pendingReplaceDishId, setPendingReplaceDishId] = useState<string | null>(null);
  const [addingDishId, setAddingDishId] = useState<string | null>(null);
  const replaceDialogRef = useRef<HTMLDialogElement>(null);

  const qId = useId();
  const pId = useId();
  const eId = useId();
  const sId = useId();
  const dlgTitleId = useId();

  const searchQuery = useQuery({
    queryKey: ["restaurants", submitted],
    queryFn: () => api.searchRestaurants({ ...submitted, limit: 12 }),
  });

  const hasFilters = Boolean(
    query || cuisine || maxPrice || maxEta || spiceMin || Object.keys(submitted).length > 0,
  );

  function applySearch(nextCuisine?: string) {
    const activeCuisine = nextCuisine !== undefined ? nextCuisine : cuisine;
    setSubmitted({
      query: query.trim() || undefined,
      cuisine: activeCuisine.trim() || undefined,
      max_price_inr: maxPrice ? Number.parseInt(maxPrice, 10) : undefined,
      max_eta_minutes: maxEta ? Number.parseInt(maxEta, 10) : undefined,
      spice_min: spiceMin ? Number.parseInt(spiceMin, 10) : undefined,
    });
  }

  function handleSearch(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    applySearch();
  }

  function handleReset() {
    setQuery("");
    setCuisine("");
    setMaxPrice("");
    setMaxEta("");
    setSpiceMin("");
    setSubmitted({});
  }

  async function tryAdd(dish: DishSummary, replaceCart = false) {
    const dishId = getDishId(dish);
    if (!dishId) {
      setActionError("Missing dish ID for this item.");
      return;
    }
    setActionError(null);
    setAddingDishId(dishId);
    try {
      await onAddToCart(dishId, replaceCart);
    } catch (err) {
      if (err instanceof AppApiError && err.code === "RESTAURANT_MISMATCH") {
        setPendingReplaceDishId(dishId);
        replaceDialogRef.current?.showModal();
      } else if (err instanceof AppApiError) {
        setActionError(`${err.code}: ${err.message}`);
      } else {
        setActionError("Could not add dish to cart.");
      }
    } finally {
      setAddingDishId(null);
    }
  }

  async function confirmReplace() {
    const id = pendingReplaceDishId;
    replaceDialogRef.current?.close();
    setPendingReplaceDishId(null);
    if (!id) return;
    setActionError(null);
    setAddingDishId(id);
    try {
      await onAddToCart(id, true);
    } catch (err) {
      if (err instanceof AppApiError) {
        setActionError(`${err.code}: ${err.message}`);
      } else {
        setActionError("Could not replace cart.");
      }
    } finally {
      setAddingDishId(null);
    }
  }

  const data = searchQuery.data;

  return (
    <section className="panel-scroll" aria-label="Browse eligible restaurants and dishes">
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-end", gap: "0.75rem", flexWrap: "wrap" }}>
        <div>
          <h1 style={{ fontSize: "1.3rem" }}>Browse Safe Menu</h1>
          <p className="hint">
            Filtered directly in PostgreSQL using your active diet and allergen guardrails.
          </p>
        </div>
        {data && (
          <span className="badge nums">
            {data.results.length} restaurant{data.results.length === 1 ? "" : "s"} shown
          </span>
        )}
      </div>

      <div className="cuisine-pills" role="group" aria-label="Quick cuisine filters">
        {CUISINE_PILLS.map((item) => {
          const active = (cuisine || "") === item;
          return (
            <button
              key={item || "all"}
              type="button"
              className={`cuisine-pill ${active ? "cuisine-pill-active" : ""}`}
              aria-pressed={active}
              onClick={() => {
                setCuisine(item);
                applySearch(item);
              }}
            >
              {item || "All cuisines"}
            </button>
          );
        })}
      </div>

      <search>
        <form className="filter-grid" onSubmit={handleSearch}>
          <div className="field">
            <label htmlFor={qId}>Dish or restaurant</label>
            <input
              id={qId}
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="e.g. Dosa, Paneer"
            />
          </div>
          <div className="field">
            <label htmlFor={pId}>Max price (INR)</label>
            <input
              id={pId}
              type="text"
              inputMode="numeric"
              value={maxPrice}
              onChange={(e) => setMaxPrice(e.target.value.replace(/[^0-9]/g, ""))}
              placeholder="350"
            />
          </div>
          <div className="field">
            <label htmlFor={eId}>Max ETA (min)</label>
            <input
              id={eId}
              type="text"
              inputMode="numeric"
              value={maxEta}
              onChange={(e) => setMaxEta(e.target.value.replace(/[^0-9]/g, ""))}
              placeholder="30"
            />
          </div>
          <div className="field">
            <label htmlFor={sId}>Min spice (0–5)</label>
            <select id={sId} value={spiceMin} onChange={(e) => setSpiceMin(e.target.value)}>
              <option value="">Any</option>
              <option value="2">2+</option>
              <option value="3">3+</option>
              <option value="4">4+</option>
              <option value="5">5</option>
            </select>
          </div>
          <div style={{ display: "flex", alignItems: "flex-end", gap: "0.4rem" }}>
            <button type="submit" className="btn btn-primary" style={{ flex: 1 }}>
              <Search aria-hidden="true" size={15} />
              <span>Filter</span>
            </button>
            {hasFilters && (
              <button
                type="button"
                className="btn btn-icon"
                aria-label="Reset filters"
                title="Reset filters"
                onClick={handleReset}
              >
                <RotateCcw aria-hidden="true" size={15} />
              </button>
            )}
          </div>
        </form>
      </search>

      {actionError && (
        <div className="banner banner-error" role="alert">
          <AlertCircle aria-hidden="true" size={18} />
          <span>{actionError}</span>
        </div>
      )}

      {searchQuery.isLoading && <p className="hint">Loading eligible restaurants…</p>}
      {searchQuery.isError && (
        <div className="banner banner-error" role="alert">
          <AlertCircle aria-hidden="true" size={18} />
          <span>Failed to load restaurants. Please try again.</span>
        </div>
      )}

      {data && data.results.length === 0 && (
        <div className="banner banner-warn" role="status" style={{ flexDirection: "column" }}>
          <strong>No eligible matches found without relaxing hard rules.</strong>
          {data.conflict_summary?.negotiable_alternatives?.slice(0, 2).map((alt) => (
            <span key={alt.relaxation}>
              Relaxing {alt.relaxation.replace("RELAX_", "").replaceAll("_", " ").toLowerCase()}{" "}
              yields {alt.matching_dish_count} eligible options.
            </span>
          ))}
        </div>
      )}

      {data && data.results.length > 0 && (
        <div className="card-grid">
          {data.results.map((rest) => (
            <article key={rest.restaurant_id} className="card card-restaurant">
              <div style={{ display: "flex", justifyContent: "space-between", gap: "0.5rem" }}>
                <div>
                  <h2 style={{ fontSize: "1.06rem" }}>{rest.name}</h2>
                  <p className="hint">
                    {rest.cuisine} · {rest.city} · {rest.open_hours}
                  </p>
                </div>
                <span className="rating-pill nums">
                  <Star aria-hidden="true" size={12} fill="currentColor" />
                  {rest.rating.toFixed(1)}
                </span>
              </div>

              <div className="chip-row">
                <span className="badge nums">
                  <Clock aria-hidden="true" size={12} />
                  {rest.estimated_eta_minutes} min
                </span>
                <span className="badge nums">From ₹{rest.min_price_inr.toFixed(0)}</span>
                {rest.using_city_centroid && <span className="badge">Centroid ETA</span>}
              </div>

              <div>
                {rest.top_dishes.map((dish, dIdx) => {
                  const dishId = getDishId(dish);
                  return (
                  <div key={dishId || `${rest.restaurant_id}-${dIdx}`} className="dish-row">
                    <div style={{ minWidth: 0 }}>
                      <div className="dish-title-row">
                        <span
                          className={vegMarkClass(dish.veg_type)}
                          title={dish.jain_friendly ? "Jain veg" : dish.veg_type}
                          aria-hidden="true"
                        />
                        <strong style={{ fontSize: "0.9rem" }}>{dish.name}</strong>
                      </div>
                      <div className="chip-row" style={{ marginBlockStart: "0.28rem" }}>
                        <span className="badge badge-brand nums">
                          ₹{dish.price_inr.toFixed(0)}
                        </span>
                        <span className="badge">{dish.jain_friendly ? "jain" : dish.veg_type}</span>
                        <span className="badge nums">
                          <Flame aria-hidden="true" size={11} />
                          {dish.spice_level}
                        </span>
                      </div>
                      {dish.allergens.length > 0 && (
                        <p className="hint" style={{ marginTop: "0.22rem", fontSize: "0.75rem" }}>
                          Allergens: {dish.allergens.join(", ")}
                        </p>
                      )}
                      {dish.duplicate_name_notice && (
                        <p className="hint" style={{ fontSize: "0.74rem" }}>
                          ID: {dishId} (duplicate dish name)
                        </p>
                      )}
                    </div>
                    <button
                      type="button"
                      className="btn btn-sm btn-primary"
                      aria-label={`Add ${dish.name} (${dishId}) to cart`}
                      disabled={!dishId || addingDishId === dishId}
                      onClick={() => void tryAdd(dish)}
                    >
                      <Plus aria-hidden="true" size={14} />
                      <span>Add</span>
                    </button>
                  </div>
                  );
                })}
              </div>
            </article>
          ))}
        </div>
      )}

      {data && <p className="hint">{data.allergen_disclaimer}</p>}

      <dialog
        ref={replaceDialogRef}
        aria-labelledby={dlgTitleId}
        onClose={() => {
          if (replaceDialogRef.current) replaceDialogRef.current.returnValue = "";
        }}
      >
        <h1 id={dlgTitleId} style={{ fontSize: "1.18rem", marginBlockEnd: "0.5rem" }}>
          Switch restaurant?
        </h1>
        <p className="hint" style={{ fontSize: "0.9rem", marginBlockEnd: "1.1rem" }}>
          Your cart currently contains items from another restaurant. Adding this dish will
          replace your existing cart.
        </p>
        <div style={{ display: "flex", gap: "0.6rem", justifyContent: "flex-end" }}>
          <button
            type="button"
            className="btn"
            autoFocus
            onClick={() => {
              replaceDialogRef.current?.close();
              setPendingReplaceDishId(null);
            }}
          >
            Keep current cart
          </button>
          <button type="button" className="btn btn-accent" onClick={() => void confirmReplace()}>
            Replace cart
          </button>
        </div>
      </dialog>
    </section>
  );
}
