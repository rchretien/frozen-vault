const mutationFeedback = document.querySelector("[data-mutation-feedback]");
const mutationStatus = document.querySelector("[data-mutation-status]");
const mutationRecovery = document.querySelector("[data-mutation-recover]");
let pendingMutation = null;

function releasePendingMutation() {
  if (pendingMutation) {
    pendingMutation.form.removeAttribute("aria-busy");
    pendingMutation.submitter?.removeAttribute("aria-disabled");
    pendingMutation = null;
  }
}

function reportUnconfirmedMutation() {
  releasePendingMutation();
  mutationRecovery.hidden = true;
  mutationStatus.textContent = "Couldn’t confirm the change. Check inventory before retrying.";
}

mutationRecovery?.addEventListener("click", () => {
  reportUnconfirmedMutation();
  mutationFeedback.querySelector("a").focus();
});

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (!(form instanceof HTMLFormElement) || event.defaultPrevented) {
    return;
  }

  const pendingMessage = form.dataset.pendingMessage;
  if (pendingMessage && pendingMutation) {
    event.preventDefault();
    return;
  }

  const photo = Array.from(form.querySelectorAll("input[data-max-photo-bytes]")).find(
    (input) => input.files?.length
  );
  if (photo) {
    const overLimit = photo.files[0].size > Number(photo.dataset.maxPhotoBytes);
    photo.setCustomValidity(overLimit ? photo.dataset.photoSizeError : "");
    if (overLimit) {
      event.preventDefault();
      photo.reportValidity();
      return;
    }
  }

  const message = form.dataset.confirm;
  if (message && !window.confirm(message)) {
    event.preventDefault();
    return;
  }

  if (pendingMessage) {
    const submitter = event.submitter;
    pendingMutation = { form, submitter };
    form.setAttribute("aria-busy", "true");
    // Keep the named "Create anyway" submitter in the native form payload.
    submitter?.setAttribute("aria-disabled", "true");
    mutationFeedback.hidden = false;
    mutationRecovery.hidden = Boolean(window.navigation);
    mutationStatus.textContent = pendingMessage;
  }
});

document.addEventListener("formdata", ({ target, formData }) => {
  if (target === pendingMutation?.form) {
    formData.set("show_confirmation", "true");
  }
}, true);

window.navigation?.addEventListener("navigate", (event) => {
  const attempt = pendingMutation;
  if (!attempt || !event.formData || event.destination.url !== attempt.form.action) {
    return;
  }

  event.signal.addEventListener("abort", () => {
    if (pendingMutation === attempt) {
      reportUnconfirmedMutation();
    }
  }, { once: true });
});

const pageUrl = new URL(window.location.href);
const hasFlash = pageUrl.searchParams.has("flash");
if (hasFlash) {
  pageUrl.searchParams.delete("flash");
  pageUrl.searchParams.delete("flash_level");
  window.history.replaceState(window.history.state, "", pageUrl);
}

window.addEventListener("pageshow", (event) => {
  if (!event.persisted) {
    return;
  }
  releasePendingMutation();
  mutationFeedback.hidden = true;
  mutationStatus.textContent = "";
  if (hasFlash) {
    document.querySelector(".app-shell > .flash")?.remove();
  }
});

document.addEventListener("change", (event) => {
  const photo = event.target;
  if (!(photo instanceof HTMLInputElement) || !photo.matches("input[data-max-photo-bytes]")) {
    return;
  }

  photo.setCustomValidity("");
  if (photo.files?.length) {
    photo.form?.querySelectorAll("input[data-max-photo-bytes]").forEach((input) => {
      if (input !== photo) {
        input.value = "";
        input.setCustomValidity("");
      }
    });
  }
  const selection = photo.form?.querySelector("[data-photo-selection]");
  if (selection) {
    const filename = photo.files?.[0]?.name || "";
    selection.hidden = !filename;
    selection.querySelector("[data-photo-filename]").textContent = filename;
  }
});

const vendorExpiryPicker = document.querySelector("[data-vendor-expiry-picker]");
const vendorExpiryField = vendorExpiryPicker?.form.elements.namedItem("expiry_date_date");

function syncVendorExpiryPicker() {
  const date = vendorExpiryField.value.trim();
  vendorExpiryPicker.value = /^\d{2}\/\d{2}\/\d{4}$/.test(date)
    ? date.split("/").reverse().join("-")
    : "";
}

if (vendorExpiryPicker?.type === "date") {
  syncVendorExpiryPicker();
  vendorExpiryField.addEventListener("input", syncVendorExpiryPicker);
  vendorExpiryPicker.addEventListener("change", () => {
    vendorExpiryField.value = vendorExpiryPicker.value.split("-").reverse().join("/");
  });
  vendorExpiryPicker.addEventListener("click", () => vendorExpiryPicker.showPicker?.());
  vendorExpiryPicker.addEventListener("keydown", (event) => {
    if ((event.key === "Enter" || event.key === " ") && vendorExpiryPicker.showPicker) {
      event.preventDefault();
      vendorExpiryPicker.showPicker();
    }
  });
  vendorExpiryPicker.parentElement.hidden = false;
}

const AUTOCOMPLETE_DELAY = 200;
let autocompleteTimer = null;
let autocompleteRequest = null;

const PRODUCT_TYPE_ALIASES = {
  preparation: ["preparations"],
  pork: ["porc"],
  chicken: ["poulet"],
  turkey: ["dinde"],
  beef: ["boeuf", "bœuf"],
  "salmon trout": ["truite saumonée"],
  saithe: ["lieu noir"],
  "nile perch": ["perche du nil"],
  salmon: ["saumon"],
  redfish: ["sébaste"],
  whiting: ["merlan"],
  haddock: ["aiglein", "aiglefin", "églefin"],
};

function normalizeProductTypeTerm(value) {
  return value
    .normalize("NFKD")
    .toLocaleLowerCase()
    .replace(/\p{M}/gu, "")
    .replace(/[^\p{L}\p{N}]+/gu, " ")
    .trim();
}

function findInferredProductType(input, select) {
  const productName = ` ${normalizeProductTypeTerm(input.value)} `;
  const matches = [...select.options]
    .map((option) => {
      const label = normalizeProductTypeTerm(option.textContent);
      const term = [label, ...(PRODUCT_TYPE_ALIASES[label] ?? [])]
        .map(normalizeProductTypeTerm)
        .filter((term) => productName.includes(` ${term} `))
        .sort((left, right) => right.length - left.length)[0];
      return term ? { option, term } : null;
    })
    .filter(Boolean)
    .sort((left, right) => right.term.length - left.term.length);

  const isAmbiguous =
    matches.length > 1 &&
    matches[1].term.length === matches[0].term.length &&
    matches[1].option !== matches[0].option;
  if (!matches.length || isAmbiguous) {
    return null;
  }
  return matches[0].option;
}

function inferProductType(input) {
  const select = input.form?.elements.namedItem("product_type");
  if (!(select instanceof HTMLSelectElement) || select.dataset.userSelected === "true") {
    return;
  }

  select.dataset.defaultValue ??= select.value;
  const option = findInferredProductType(input, select);
  if (!option && select.dataset.inferred !== "true") {
    return;
  }

  select.value = option?.value ?? select.dataset.defaultValue;
  select.dataset.inferred = String(Boolean(option));
  const status = input.form.querySelector("[data-product-type-inference-status]");
  if (status) {
    status.textContent = option ? `Suggested from product name: ${option.textContent}` : "";
  }
}

function getProductNameSuggestions(input) {
  return document.getElementById(input.getAttribute("aria-controls"));
}

function closeProductNameSuggestions(input) {
  window.clearTimeout(autocompleteTimer);
  autocompleteRequest?.abort();
  const suggestions = getProductNameSuggestions(input);
  if (suggestions) {
    suggestions.hidden = true;
    suggestions.replaceChildren();
  }
  input.setAttribute("aria-expanded", "false");
  input.removeAttribute("aria-activedescendant");
}

function selectProductName(input, option, dismissKeyboard = false) {
  input.value = option.dataset.productName;
  closeProductNameSuggestions(input);
  if (input.matches("[data-infer-product-type]")) {
    inferProductType(input);
  }

  let changedOnBlur = false;
  if (dismissKeyboard) {
    // A real edit can already fire change on blur; don't apply the search twice.
    const markChanged = () => { changedOnBlur = true; };
    input.addEventListener("change", markChanged, { once: true });
    input.blur();
    input.removeEventListener("change", markChanged);
  }
  if (!changedOnBlur) {
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }
  input.dispatchEvent(new Event("product-name-selected", { bubbles: true }));
}

function renderProductNameSuggestions(input, names) {
  const suggestions = getProductNameSuggestions(input);
  if (!suggestions) {
    return;
  }

  suggestions.replaceChildren(
    ...names.map(({ name }, index) => {
      const option = document.createElement("div");
      option.id = `${suggestions.id}-option-${index}`;
      option.className = "product-name-suggestion";
      option.dataset.productName = name;
      option.setAttribute("role", "option");
      option.textContent = name;
      return option;
    })
  );
  suggestions.hidden = names.length === 0;
  input.setAttribute("aria-expanded", String(names.length > 0));
}

document.addEventListener("input", (event) => {
  const input = event.target;
  if (!(input instanceof HTMLInputElement) || !input.matches("[data-product-name-autocomplete]")) {
    return;
  }

  if (input.matches("[data-infer-product-type]")) {
    inferProductType(input);
  }

  closeProductNameSuggestions(input);

  const query = input.value.trim();
  if (!query) {
    return;
  }

  autocompleteTimer = window.setTimeout(async () => {
    const controller = new AbortController();
    autocompleteRequest = controller;

    try {
      const url = new URL(input.dataset.autocompleteUrl, window.location.origin);
      url.searchParams.set("name", query);
      const response = await fetch(url, { signal: controller.signal });
      if (!response.ok) {
        return;
      }

      const body = await response.json();
      if (controller.signal.aborted || input.value.trim() !== query) {
        return;
      }

      renderProductNameSuggestions(input, body.names);
    } catch (error) {
      if (!controller.signal.aborted && error.name !== "AbortError") {
        closeProductNameSuggestions(input);
      }
    } finally {
      if (autocompleteRequest === controller) {
        autocompleteRequest = null;
      }
    }
  }, AUTOCOMPLETE_DELAY);
});

document.addEventListener("change", (event) => {
  const select = event.target;
  if (!(select instanceof HTMLSelectElement) || select.name !== "product_type") {
    return;
  }

  const input = select.form?.querySelector("[data-infer-product-type]");
  if (input) {
    select.dataset.userSelected = "true";
    const status = select.form.querySelector("[data-product-type-inference-status]");
    if (status) {
      status.textContent = "";
    }
  }
});

document.addEventListener("keydown", (event) => {
  const input = event.target;
  if (!(input instanceof HTMLInputElement) || !input.matches("[data-product-name-autocomplete]")) {
    return;
  }

  const options = [...(getProductNameSuggestions(input)?.children ?? [])];
  const activeIndex = options.findIndex((option) => option.getAttribute("aria-selected") === "true");

  if (event.key === "Escape") {
    closeProductNameSuggestions(input);
    return;
  }
  if (event.key === "Enter" && activeIndex >= 0) {
    event.preventDefault();
    selectProductName(input, options[activeIndex]);
    return;
  }
  if (!options.length || !["ArrowDown", "ArrowUp"].includes(event.key)) {
    return;
  }

  event.preventDefault();
  const nextIndex =
    event.key === "ArrowDown"
      ? (activeIndex + 1) % options.length
      : (Math.max(activeIndex, 0) - 1 + options.length) % options.length;
  options.forEach((option, index) => {
    option.setAttribute("aria-selected", String(index === nextIndex));
    option.classList.toggle("is-active", index === nextIndex);
  });
  const activeOption = options[nextIndex];
  input.setAttribute("aria-activedescendant", activeOption.id);
  activeOption.scrollIntoView({ block: "nearest" });
});

let touchedProductNameOption = null;
document.addEventListener("pointerdown", (event) => {
  const option = event.target.closest("[data-product-name]");
  touchedProductNameOption = event.pointerType === "touch" ? option : null;
  document.querySelectorAll("[data-product-name-autocomplete]").forEach((input) => {
    if (!input.closest("[data-product-name-field]")?.contains(event.target)) {
      closeProductNameSuggestions(input);
    }
  });
});

document.addEventListener("pointercancel", () => {
  touchedProductNameOption = null;
});

document.addEventListener("mousedown", (event) => {
  if (event.target.closest("[data-product-name]")) {
    // Keep the input focused until the click; touch scrolling is already resolved by now.
    event.preventDefault();
  }
});

document.addEventListener("click", (event) => {
  const option = event.target.closest("[data-product-name]");
  const input = option?.closest("[data-product-name-field]")
    ?.querySelector("[data-product-name-autocomplete]");
  if (input) {
    event.preventDefault();
    const isTouch = event.pointerType === "touch" ||
      (event.detail > 0 && option === touchedProductNameOption);
    touchedProductNameOption = null;
    selectProductName(input, option, isTouch);
  }
});

document.addEventListener("focusout", (event) => {
  if (event.target.matches("[data-product-name-autocomplete]")) {
    closeProductNameSuggestions(event.target);
  }
});

function setupInventoryControls(signal) {
  const inventoryControls = document.getElementById("inventory-controls");
  const query = inventoryControls.elements.namedItem("q");
  inventoryControls.querySelector("[data-native-inventory-submit]").hidden = Boolean(window.htmx);
  const filterError = inventoryControls.querySelector("[data-inventory-filter-error]");
  const errorMessage = filterError.querySelector("[role=alert]");
  const retryFilters = filterError.querySelector("button");
  const productLinks = () => [...document.querySelectorAll("#inventory-results .product-card-main")];
  let latestRequest;

  inventoryControls.addEventListener("submit", () => {
    closeProductNameSuggestions(query);
    query.blur();
  });
  retryFilters.addEventListener("click", () => inventoryControls.requestSubmit());

  function prepareInventoryLink(event) {
    const link = event.target.closest(".load-more-button, #inventory-scope a, [data-inventory-add]");
    if (!link) {
      return;
    }

    const destination = new URL(link.href);
    const formFilters = [...new FormData(inventoryControls)].filter(([, value]) =>
      typeof value === "string"
    );
    if (link.hasAttribute("data-inventory-add")) {
      const returnUrl = new URL(inventoryControls.action);
      for (const [name, value] of formFilters) {
        returnUrl.searchParams.set(name, value.trim());
      }
      destination.searchParams.set("return_to", returnUrl.pathname + returnUrl.search);
      link.href = destination.href;
      return;
    }

    if (link.closest("#inventory-scope")) {
      for (const [name, value] of formFilters) {
        if (name !== "urgency" && destination.searchParams.has(name)) {
          destination.searchParams.set(name, value.trim());
        }
      }
      link.href = destination.href;
      return;
    }

    if (event.type === "click" && formFilters.some(([name, value]) =>
      name !== "limit" && destination.searchParams.has(name) &&
      value.trim() !== destination.searchParams.get(name)
    )) {
      event.preventDefault();
      event.stopPropagation();
      document.getElementById("load-more-error").textContent =
        "Apply the current filters before loading more products.";
    }
  }

  for (const event of ["click", "auxclick", "contextmenu"]) {
    document.addEventListener(event, prepareInventoryLink, { capture: true, signal });
  }

  document.addEventListener("htmx:beforeRequest", (event) => {
    const { detail } = event;
    if (detail.target.id !== "inventory-results") {
      return;
    }
    if (!historyNotice.hidden) {
      event.preventDefault();
      return;
    }

    const source = detail.elt;
    const keyboardLoadMore = source.matches(".load-more-button") &&
      source === document.activeElement &&
      detail.requestConfig.triggeringEvent?.detail === 0;
    latestRequest = {
      xhr: detail.xhr,
      source,
      previousProducts: keyboardLoadMore ? new Set(productLinks().map((link) => link.pathname)) : null,
    };
  }, { signal });

  function showInventoryRequestError({ detail }) {
    if (detail.xhr !== latestRequest?.xhr) {
      return;
    }

    if (latestRequest.source === inventoryControls) {
      filterError.hidden = false;
      errorMessage.textContent = "Couldn’t apply filters. The previous results are still shown.";
    } else if (latestRequest.source.matches(".load-more-button")) {
      document.getElementById("load-more-error").textContent =
        "Couldn’t load more products. Try again.";
    }
  }

  for (const event of ["htmx:sendError", "htmx:responseError", "htmx:timeout"]) {
    document.addEventListener(event, showInventoryRequestError, { signal });
  }

  document.addEventListener("htmx:afterSwap", (event) => {
    if (event.target.id !== "inventory-results" || event.detail.xhr !== latestRequest?.xhr) {
      return;
    }

    const heading = event.target.querySelector(".list-header h3");
    const { source, previousProducts } = latestRequest;
    if (source === inventoryControls) {
      if (document.activeElement === retryFilters) {
        heading.focus();
      }
      filterError.hidden = true;
      errorMessage.textContent = "";
    } else if (previousProducts && document.activeElement === document.body) {
      const firstNewProduct = productLinks().find((link) => !previousProducts.has(link.pathname));
      (firstNewProduct || heading).focus();
    }
  }, { signal });

  setupInventoryPhotoSearch(signal);
}

function formatLabelExpiry(label) {
  return label.expiry_date?.split("-").reverse().join("/");
}

async function analyzeProductPhoto(input, { url, status, signal, unavailable }) {
  status.textContent = "";
  const photo = input?.files[0];
  if (!photo) {
    return null;
  }
  if (photo.size > Number(input.dataset.maxPhotoBytes)) {
    status.textContent = input.dataset.photoSizeError;
    return null;
  }
  if (!url) {
    status.textContent = unavailable;
    return null;
  }

  const body = new FormData();
  body.append("photo", photo);
  status.textContent = "Analyzing label…";
  try {
    const response = await fetch(url, { method: "POST", body, signal });
    if (response.status !== 400 && !response.ok) {
      throw new Error("Label analysis failed");
    }
    const label = await response.json();
    if (signal.aborted) {
      return null;
    }
    if (response.status === 400) {
      status.textContent = label.detail;
      return null;
    }
    return label;
  } catch {
    if (!signal.aborted) {
      status.textContent = unavailable;
    }
    return null;
  }
}

const analyzeLabelCheckbox = document.querySelector('input[name="analyze_label"]');
if (analyzeLabelCheckbox) {
  const form = analyzeLabelCheckbox.form;
  const status = form.querySelector("[data-label-analysis-status]");
  const photoInputs = [...form.querySelectorAll("input[data-max-photo-bytes]")];
  const fields = ["product_name", "product_type", "quantity", "unit", "expiry_date_date"];
  const edited = new Set(analyzeLabelCheckbox.hasAttribute("data-preserve-form-values")
    ? fields.filter((name) => form.elements.namedItem(name).value)
    : []);
  const suggestions = new Map();
  const unavailable = "Label analysis is unavailable. You can keep the photo and enter the details manually.";
  let analysisRequest;

  function rememberEdit(event) {
    const name = event.target === vendorExpiryPicker ? "expiry_date_date" : event.target.name;
    if (name === "quantity" || name === "unit") {
      edited.add("quantity");
      edited.add("unit");
    } else if (fields.includes(name)) {
      edited.add(name);
    }
  }

  function setValue(name, value) {
    const field = form.elements.namedItem(name);
    field.value = value;
    if (name === "expiry_date_date") {
      syncVendorExpiryPicker();
    } else if (name === "product_type") {
      form.querySelector("[data-product-type-inference-status]").textContent = "";
    }
  }

  async function analyzePhoto(input) {
    analysisRequest?.abort();
    if (!analyzeLabelCheckbox.checked) {
      status.textContent = "";
      return;
    }

    const controller = new AbortController();
    analysisRequest = controller;
    const label = await analyzeProductPhoto(input, {
      url: analyzeLabelCheckbox.dataset.labelAnalysisUrl,
      signal: controller.signal,
      status,
      unavailable,
    });
    if (!label || controller.signal.aborted) {
      return;
    }

    const values = {
      product_name: label.product_name?.trim() || null,
      product_type: label.product_type,
      quantity: label.quantity_grams,
      unit: label.quantity_grams ? "g" : null,
      expiry_date_date: formatLabelExpiry(label),
    };
    const readable = Object.entries(values).filter(([, value]) => value != null);
    for (const [name, value] of readable) {
      if (!edited.has(name)) {
        const field = form.elements.namedItem(name);
        suggestions.set(name, {
          previous: suggestions.get(name)?.previous ?? field.value,
          value: String(value),
        });
        setValue(name, value);
      }
    }
    if (!readable.length) {
      status.textContent = "No readable product label found. You can keep the photo and enter the details manually.";
    } else if (readable.length < fields.length) {
      status.textContent = "Some label details couldn’t be read. Check the suggestions and fill in the remaining fields.";
    } else {
      status.textContent = "Label read. Review the product details before saving.";
    }
  }

  form.addEventListener("input", rememberEdit);
  form.querySelector("[data-remove-photo]").addEventListener("click", () => {
    const selected = photoInputs.find((input) => input.files.length);
    if (!selected) {
      return;
    }
    photoInputs.forEach((input) => {
      input.value = "";
      input.setCustomValidity("");
    });
    selected.focus();
    selected.dispatchEvent(new Event("change", { bubbles: true }));
  });

  form.addEventListener("change", (event) => {
    rememberEdit(event);
    if (event.target === analyzeLabelCheckbox) {
      analyzePhoto(photoInputs.find((input) => input.files.length));
    } else if (photoInputs.includes(event.target)) {
      for (const [name, { previous, value }] of suggestions) {
        if (!edited.has(name) && form.elements.namedItem(name).value === value) {
          setValue(name, previous);
        }
      }
      suggestions.clear();
      analyzePhoto(event.target);
    }
  });
}

function setupInventoryPhotoSearch(signal) {
  const photoSearch = document.querySelector("[data-photo-search]");
  const form = photoSearch.closest("form");
  const query = form.elements.namedItem("q");
  const status = photoSearch.querySelector("[data-label-analysis-status]");
  let searchRequest;

  function cancelPhotoSearch() {
    searchRequest?.abort();
    status.textContent = "";
  }

  query.addEventListener("input", cancelPhotoSearch);
  query.addEventListener("change", cancelPhotoSearch);
  signal.addEventListener("abort", cancelPhotoSearch, { once: true });
  photoSearch.addEventListener("change", async (event) => {
    const input = event.target;
    if (!input.matches("input[type=file]") || !input.files.length) {
      return;
    }
    searchRequest?.abort();
    const controller = new AbortController();
    searchRequest = controller;
    const analysis = analyzeProductPhoto(input, {
      url: photoSearch.dataset.labelAnalysisUrl,
      signal: controller.signal,
      status,
      unavailable: "Label analysis is unavailable. You can still search by name.",
    });
    input.value = "";
    const label = await analysis;
    if (!label || controller.signal.aborted) {
      return;
    }

    const name = label.product_name?.trim();
    const expiry = formatLabelExpiry(label);
    const clues = [
      label.quantity_grams ? `Label weight: ${label.quantity_grams} g.` : "",
      expiry ? `Vendor expiry on label: ${expiry}.` : "",
    ].filter(Boolean);
    if (!name) {
      status.textContent = ["No readable product name found. You can still search by name.", ...clues].join(" ");
      return;
    }

    closeProductNameSuggestions(query);
    query.value = name;
    status.textContent = [`Search from label: “${name}”.`, ...clues].join(" ");
    form.requestSubmit();
  });
}

const historyNotice = document.querySelector("[data-inventory-history]");
if (historyNotice) {
  const frame = document.querySelector("[hx-history-elt]");
  const status = historyNotice.querySelector("[role=status]");
  const retry = historyNotice.querySelector("button");
  let controls = new AbortController();
  let historyRequest;
  setupInventoryControls(controls.signal);

  retry.addEventListener("click", () => {
    // Retry restoration at the current history entry without leaving the page.
    window.dispatchEvent(new PopStateEvent("popstate", { state: history.state }));
  });

  document.addEventListener("htmx:historyCacheMiss", ({ detail }) => {
    const previousRequest = historyRequest;
    historyRequest = detail.xhr;
    previousRequest?.abort();
    historyRequest.timeout = 10_000;

    frame.inert = true;
    historyNotice.hidden = false;
    retry.hidden = true;
    status.textContent = "Restoring inventory…";
    htmx.trigger("#inventory-controls", "htmx:abort");

    detail.xhr.addEventListener("loadend", () => {
      if (historyRequest === detail.xhr) {
        historyRequest = null;
        status.textContent = "Couldn’t restore this view. The previous results are still shown.";
        retry.hidden = false;
        retry.focus();
      }
    }, { once: true });
  });

  document.addEventListener("htmx:historyRestore", () => {
    historyRequest = null;
    frame.inert = false;
    historyNotice.hidden = true;
    controls.abort();
    controls = new AbortController();
    setupInventoryControls(controls.signal);
  });
}

const quantityUpdates = new Map();
let activeInventoryRead;

function showQuantityPending(widget, state) {
  widget.setAttribute("aria-busy", String(state.pending));
  widget.querySelector("fieldset").disabled = true;
  widget.querySelector("[data-quantity-status]").textContent = state.message;
  widget.querySelector("[data-quantity-refresh]").hidden = state.pending;
}

function trackInventoryQuantityRead(xhr) {
  const updates = new Map();
  activeInventoryRead = updates;
  xhr.addEventListener("loadend", () => {
    if (activeInventoryRead === updates) {
      activeInventoryRead = undefined;
    }
  }, { once: true });
}

function restoreQuantityControls() {
  // A list response that started before an adjustment may contain the older count.
  for (const [id, content] of activeInventoryRead ?? []) {
    document.getElementById(id)?.querySelector("[data-quantity-content]").replaceWith(content);
  }
  for (const [id, state] of quantityUpdates) {
    const widget = document.getElementById(id);
    if (widget?.querySelector("fieldset")) {
      showQuantityPending(widget, state);
    }
  }
}

document.addEventListener("htmx:beforeSend", ({ detail }) => {
  if (detail.target.id === "inventory-results") {
    trackInventoryQuantityRead(detail.xhr);
  }
});
document.addEventListener("htmx:historyCacheMiss", ({ detail }) => {
  trackInventoryQuantityRead(detail.xhr);
});
document.addEventListener("htmx:historyRestore", restoreQuantityControls);
document.addEventListener("htmx:afterSwap", ({ target }) => {
  if (target.id === "inventory-results") {
    restoreQuantityControls();
  }
});

async function updateProductQuantity(widget, submitter) {
  const previous = quantityUpdates.get(widget.id);
  if (previous?.pending || (previous && submitter)) {
    return;
  }

  const form = widget.querySelector("[data-quantity-form]");
  const url = new URL(form.action);
  const body = submitter ? new FormData(form) : undefined;
  if (submitter) {
    url.searchParams.set("fragment", "1");
    body.set("delta", submitter.value);
  } else {
    url.searchParams.set("return_to", form.elements.namedItem("return_to").value);
  }

  const hadFocus = widget.contains(document.activeElement);
  const state = {
    pending: true,
    message: submitter ? "Updating quantity…" : "Refreshing quantity…",
  };
  quantityUpdates.set(widget.id, state);
  showQuantityPending(widget, state);

  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 10_000);
  let content;
  let message;
  try {
    const response = await fetch(url, {
      method: submitter ? "POST" : "GET",
      body,
      signal: controller.signal,
      redirect: "error",
    });
    if (!response.ok && response.status !== 409 && response.status !== 404) {
      throw new Error("Quantity request failed");
    }
    const html = new DOMParser().parseFromString(await response.text(), "text/html");
    const result = html.getElementById(widget.id);
    content = result?.querySelector("[data-quantity-content]");
    if (!content) {
      throw new Error("Quantity response is missing");
    }
    message = result.querySelector("[data-quantity-status]").textContent.trim();
  } catch {
    state.pending = false;
    state.message = submitter
      ? "Couldn’t confirm the change. Refresh the quantity before adjusting it again."
      : "Couldn’t refresh the quantity. Try again.";
  } finally {
    window.clearTimeout(timeout);
  }

  const current = document.getElementById(widget.id);
  const restoreFocus = current === widget && hadFocus &&
    (document.activeElement === document.body || widget.contains(document.activeElement));
  if (!content) {
    if (current?.querySelector("fieldset")) {
      showQuantityPending(current, state);
      if (restoreFocus) {
        current.querySelector("[data-quantity-refresh]").focus({ preventScroll: true });
      }
    }
    return;
  }

  quantityUpdates.delete(widget.id);
  activeInventoryRead?.set(widget.id, content.cloneNode(true));
  if (!current) {
    return;
  }
  current.querySelector("[data-quantity-content]").replaceWith(content);
  current.setAttribute("aria-busy", "false");
  current.querySelector("[data-quantity-refresh]").hidden = true;
  const value = content.querySelector("[data-quantity-value]")?.textContent.trim();
  current.querySelector("[data-quantity-status]").textContent = message || `Quantity: ${value}.`;
  if (restoreFocus) {
    const next = content.querySelector(`button[value="${submitter?.value}"]:not(:disabled)`) ??
      content.querySelector("button:not(:disabled), a") ?? current;
    next.focus({ preventScroll: true });
  }
}

document.addEventListener("submit", (event) => {
  const form = event.target;
  if (event.defaultPrevented || !form.matches("[data-quantity-form]") ||
    !event.submitter || !window.fetch || !window.AbortController) {
    return;
  }
  event.preventDefault();
  updateProductQuantity(form.closest("[data-product-quantity]"), event.submitter);
});

document.addEventListener("click", (event) => {
  const refresh = event.target.closest("[data-quantity-refresh]");
  if (refresh) {
    updateProductQuantity(refresh.closest("[data-product-quantity]"));
  }
});

const SWIPE_REVEAL_WIDTH = 108;
const SWIPE_OPEN_THRESHOLD = 54;
const SWIPE_INTENT_THRESHOLD = 10;

let activeSwipe = null;
let swipedCard = null;

function getSwipeSurface(card) {
  return card.querySelector("[data-swipe-surface]");
}

function getSwipeActions(card) {
  return card.querySelector(".product-card-swipe-actions");
}

function setSwipeActionAvailability(card, isAvailable) {
  const actions = getSwipeActions(card);
  if (!actions) {
    return;
  }

  actions.setAttribute("aria-hidden", String(!isAvailable));
  actions.querySelectorAll("button, a, input, select, textarea").forEach((element) => {
    element.tabIndex = isAvailable ? 0 : -1;
  });
}

function setCardOffset(card, offset) {
  const surface = getSwipeSurface(card);
  if (!surface) {
    return;
  }

  surface.style.transform = offset > 0 ? `translateX(${-offset}px)` : "";
}

function openSwipeCard(card) {
  card.classList.add("is-swipe-open");
  setCardOffset(card, SWIPE_REVEAL_WIDTH);
  setSwipeActionAvailability(card, true);
}

function closeSwipeCard(card) {
  card.classList.remove("is-swipe-open", "is-dragging");
  setCardOffset(card, 0);
  setSwipeActionAvailability(card, false);
}

function closeOpenSwipeCards(exceptCard = null) {
  document.querySelectorAll("[data-swipe-card].is-swipe-open").forEach((card) => {
    if (card !== exceptCard) {
      closeSwipeCard(card);
    }
  });
}

function shouldIgnoreSwipeStart(target) {
  return Boolean(target.closest(
    ".product-card-swipe-actions, .desktop-card-actions, [data-product-quantity]"
  ));
}

document.addEventListener("pointerdown", (event) => {
  // A new press is a separate action, even if the swipe didn't generate a click.
  swipedCard = null;
  if (event.button !== 0) {
    return;
  }

  const surface = event.target.closest("[data-swipe-surface]");
  if (!surface || shouldIgnoreSwipeStart(event.target)) {
    return;
  }

  const card = surface.closest("[data-swipe-card]");
  if (!card) {
    return;
  }

  closeOpenSwipeCards(card);
  activeSwipe = {
    card,
    surface,
    pointerId: event.pointerId,
    startX: event.clientX,
    startY: event.clientY,
    startOffset: card.classList.contains("is-swipe-open") ? SWIPE_REVEAL_WIDTH : 0,
    currentOffset: card.classList.contains("is-swipe-open") ? SWIPE_REVEAL_WIDTH : 0,
    hasHorizontalIntent: false,
    didSwipe: false,
  };
});

document.addEventListener("pointermove", (event) => {
  if (!activeSwipe || activeSwipe.pointerId !== event.pointerId) {
    return;
  }

  const deltaX = event.clientX - activeSwipe.startX;
  const deltaY = event.clientY - activeSwipe.startY;
  const absX = Math.abs(deltaX);
  const absY = Math.abs(deltaY);

  if (!activeSwipe.hasHorizontalIntent) {
    if (absX < SWIPE_INTENT_THRESHOLD && absY < SWIPE_INTENT_THRESHOLD) {
      return;
    }

    if (absY > absX) {
      activeSwipe = null;
      return;
    }

    activeSwipe.hasHorizontalIntent = true;
    activeSwipe.card.classList.add("is-dragging");
    activeSwipe.surface.setPointerCapture(event.pointerId);
  }

  event.preventDefault();
  const nextOffset = Math.min(
    SWIPE_REVEAL_WIDTH,
    Math.max(0, activeSwipe.startOffset - deltaX)
  );
  activeSwipe.currentOffset = nextOffset;
  activeSwipe.didSwipe = activeSwipe.didSwipe || Math.abs(nextOffset - activeSwipe.startOffset) > 8;
  setCardOffset(activeSwipe.card, nextOffset);
});

function finishSwipe(event) {
  if (!activeSwipe || activeSwipe.pointerId !== event.pointerId) {
    return;
  }

  const swipe = activeSwipe;
  activeSwipe = null;
  swipe.card.classList.remove("is-dragging");

  if (!swipe.hasHorizontalIntent) {
    return;
  }

  if (swipe.didSwipe && event.type === "pointerup") {
    swipedCard = swipe.card;
  }

  if (swipe.currentOffset >= SWIPE_OPEN_THRESHOLD) {
    openSwipeCard(swipe.card);
  } else {
    closeSwipeCard(swipe.card);
  }
}

document.addEventListener("pointerup", finishSwipe);
document.addEventListener("pointercancel", finishSwipe);

document.addEventListener(
  "click",
  (event) => {
    const card = event.target.closest("[data-swipe-card]");
    if (event.detail > 0 && card && card === swipedCard) {
      event.preventDefault();
      event.stopPropagation();
      swipedCard = null;
      return;
    }

    if (!card) {
      closeOpenSwipeCards();
    }
  },
  true
);

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    closeOpenSwipeCards();
  }
});

document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll("[data-swipe-card]").forEach((card) => {
    setSwipeActionAvailability(card, card.classList.contains("is-swipe-open"));
  });
});
