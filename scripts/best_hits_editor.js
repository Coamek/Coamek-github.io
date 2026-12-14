(() => {
    const config = JSON.parse(document.querySelector("#best-hits-editor-config").textContent);
    const gallery = document.querySelector(".photo-flow");
    if (!gallery) return;
    const figures = new Map([...gallery.querySelectorAll("figure")].map(figure => [figure.querySelector("img").getAttribute("src"), figure]));
    let order = [...figures.keys()];
    let savedOrder = [...order];
    let selected = null;
    let dragging = null;
    let dropTarget = null;
    let dropAfter = false;
    let saving = false;
    let pointer = null;
    let dragPreview = null;
    let scrollFrame = null;
    let suppressClick = false;
    const toolbar = document.createElement("aside");
    toolbar.className = "best-hits-editor-bar";
    toolbar.setAttribute("aria-label", "Photo organizer");
    toolbar.innerHTML = `<div><p><strong data-editor-title></strong> <span role="status" aria-live="polite" data-status>Drag photos to reorder</span></p>
        <p class="best-hits-editor-help" data-editor-help></p></div>
        <div class="best-hits-editor-actions"><button type="button" data-action="earlier" disabled>Move earlier</button>
        <button type="button" data-action="later" disabled>Move later</button>
        <button type="button" data-action="reset" disabled>Reset changes</button>
        <button type="button" data-action="save" disabled>Save order</button></div>`;
    toolbar.querySelector("[data-editor-title]").textContent = `Arrange ${config.title || "Best Hits"}`;
    const isBestHits = !config.gallery || config.gallery === "photography-best-hits.html";
    toolbar.querySelector("[data-editor-help]").textContent = `${isBestHits ? "First four photos make the cover." : "First photo makes the gallery cover."} Select a photo to use the move buttons.`;
    if (config.galleries?.length) {
        const picker = document.createElement("select");
        picker.className = "photo-organizer-picker";
        picker.setAttribute("aria-label", "Choose photo gallery");
        config.galleries.forEach(item => picker.add(new Option(item.label, item.filename, false, item.filename === config.gallery)));
        picker.addEventListener("change", () => {
            const target = picker.value;
            picker.value = config.gallery;
            location.href = `/_photo-organizer?gallery=${encodeURIComponent(target)}`;
        });
        toolbar.insertBefore(picker, toolbar.querySelector(".best-hits-editor-actions"));
    }
    document.body.classList.add("best-hits-editing");
    document.body.prepend(toolbar);
    const sizeToolbar = () => document.body.style.setProperty("--best-hits-editor-height", `${Math.ceil(toolbar.getBoundingClientRect().height)}px`);
    sizeToolbar();
    new ResizeObserver(sizeToolbar).observe(toolbar);
    const status = toolbar.querySelector("[data-status]");
    const button = action => toolbar.querySelector(`[data-action="${action}"]`);
    const dirty = () => order.some((source, index) => source !== savedOrder[index]);

    figures.forEach((figure, source) => {
        figure.draggable = false;
        figure.dataset.editorSource = source;
        figure.querySelector("img").draggable = false;
        const badge = document.createElement("span");
        badge.className = "best-hits-position";
        badge.setAttribute("aria-hidden", "true");
        figure.append(badge);
    });

    function updateControls(message) {
        button("save").disabled = saving || !dirty();
        button("reset").disabled = saving || !dirty();
        const index = order.indexOf(selected);
        button("earlier").disabled = saving || index <= 0;
        button("later").disabled = saving || index < 0 || index === order.length - 1;
        order.forEach((source, position) => {
            const figure = figures.get(source);
            figure.classList.toggle("is-selected", source === selected);
            figure.querySelector(".best-hits-position").textContent = position + 1;
        });
        status.textContent = message || (dirty() ? "Unsaved changes" : "Drag photos to reorder");
    }

    function renderOrder() {
        gallery.replaceChildren(...order.map(source => figures.get(source)));
        gallery.dispatchEvent(new Event("photography:refresh", { bubbles: true }));
        updateControls();
    }

    function moveTo(source, target, after) {
        if (saving || source === target) return;
        order = order.filter(item => item !== source);
        order.splice(order.indexOf(target) + (after ? 1 : 0), 0, source);
        selected = source;
        renderOrder();
    }

    function moveSelected(offset) {
        const index = order.indexOf(selected);
        const next = index + offset;
        if (index < 0 || next < 0 || next >= order.length || saving) return;
        [order[index], order[next]] = [order[next], order[index]];
        renderOrder();
        requestAnimationFrame(() => figures.get(selected).scrollIntoView({ block: "nearest" }));
    }

    function clearDrop() {
        figures.forEach(figure => figure.classList.remove("drop-before", "drop-after", "is-dragging"));
        dropTarget = null;
    }

    function updateDropTarget() {
        if (!dragging || !pointer) return;
        const figure = document.elementFromPoint(pointer.x, pointer.y)?.closest(".photo-flow figure");
        figures.forEach(item => item.classList.remove("drop-before", "drop-after"));
        dropTarget = figure?.dataset.editorSource || null;
        if (dragPreview) {
            dragPreview.style.left = `${Math.min(pointer.x + 16, innerWidth - 176)}px`;
            dragPreview.style.top = `${Math.min(pointer.y + 16, innerHeight - 196)}px`;
        }
        if (!figure || dropTarget === dragging) return;
        const bounds = figure.getBoundingClientRect();
        dropAfter = pointer.x > bounds.left + bounds.width / 2;
        figure.classList.add(dropAfter ? "drop-after" : "drop-before");
    }

    function scrollWhileDragging() {
        if (!dragging || !pointer) return;
        const top = Math.max(toolbar.getBoundingClientRect().bottom, document.querySelector(".site-header").getBoundingClientRect().bottom) + 32;
        const bottom = innerHeight - 64;
        const amount = pointer.y < top ? -Math.min(22, (top - pointer.y) / 4)
            : pointer.y > bottom ? Math.min(22, (pointer.y - bottom) / 4) : 0;
        if (amount) {
            window.scrollBy({ top: amount, left: 0, behavior: "instant" });
            updateDropTarget();
        }
        scrollFrame = requestAnimationFrame(scrollWhileDragging);
    }

    function stopDragging() {
        cancelAnimationFrame(scrollFrame);
        dragPreview?.remove();
        dragPreview = null;
        const pointerId = pointer?.id;
        pointer = null;
        dragging = null;
        if (pointerId !== undefined && gallery.hasPointerCapture(pointerId)) gallery.releasePointerCapture(pointerId);
        clearDrop();
        updateControls();
    }

    gallery.addEventListener("click", event => {
        if (suppressClick) {
            event.preventDefault();
            event.stopPropagation();
            return;
        }
        const figure = event.target.closest("figure");
        if (!figure) return;
        event.preventDefault();
        event.stopPropagation();
        selected = figure.dataset.editorSource;
        updateControls();
    }, true);

    // Pointer dragging keeps the mouse wheel available while a photo is held.
    gallery.addEventListener("pointerdown", event => {
        const figure = event.target.closest("figure");
        if (!figure || saving || event.button !== 0 || event.pointerType === "touch") return;
        selected = figure.dataset.editorSource;
        pointer = { id: event.pointerId, source: selected, startX: event.clientX, startY: event.clientY, x: event.clientX, y: event.clientY };
        updateControls();
    });
    document.addEventListener("pointermove", event => {
        if (!pointer || pointer.id !== event.pointerId) return;
        pointer.x = event.clientX;
        pointer.y = event.clientY;
        if (!dragging) {
            if (Math.hypot(pointer.x - pointer.startX, pointer.y - pointer.startY) < 6) return;
            dragging = pointer.source;
            gallery.setPointerCapture(event.pointerId);
            figures.get(dragging).classList.add("is-dragging");
            dragPreview = document.createElement("img");
            dragPreview.src = figures.get(dragging).querySelector("img").src;
            dragPreview.className = "best-hits-drag-preview";
            dragPreview.alt = "";
            dragPreview.draggable = false;
            document.body.append(dragPreview);
            updateControls("Scroll with the wheel, then release to place the photo");
            scrollFrame = requestAnimationFrame(scrollWhileDragging);
        }
        event.preventDefault();
        updateDropTarget();
    });
    window.addEventListener("wheel", event => {
        if (!dragging || event.ctrlKey || !event.deltaY) return;
        event.preventDefault();
        const unit = event.deltaMode === 1 ? 20 : event.deltaMode === 2 ? innerHeight : 1;
        window.scrollBy({ top: event.deltaY * unit, left: 0, behavior: "instant" });
        updateDropTarget();
    }, { capture: true, passive: false });
    window.addEventListener("scroll", updateDropTarget, { passive: true });
    document.addEventListener("pointerup", event => {
        if (!pointer || pointer.id !== event.pointerId) return;
        if (!dragging) { stopDragging(); return; }
        updateDropTarget();
        const source = dragging, target = dropTarget, after = dropAfter;
        suppressClick = true;
        stopDragging();
        if (target) moveTo(source, target, after);
        setTimeout(() => { suppressClick = false; }, 0);
    });
    document.addEventListener("pointercancel", stopDragging);
    gallery.addEventListener("lostpointercapture", () => { if (pointer) stopDragging(); });
    document.addEventListener("keydown", event => {
        if (event.key === "Escape" && pointer) { event.preventDefault(); stopDragging(); }
        if (event.altKey && (event.key === "ArrowLeft" || event.key === "ArrowRight")) {
            event.preventDefault();
            moveSelected(event.key === "ArrowLeft" ? -1 : 1);
        }
    });
    button("earlier").addEventListener("click", () => moveSelected(-1));
    button("later").addEventListener("click", () => moveSelected(1));
    button("reset").addEventListener("click", () => { order = [...savedOrder]; renderOrder(); });
    button("save").addEventListener("click", async () => {
        saving = true;
        updateControls("Saving…");
        try {
            const response = await fetch(config.saveUrl || "/_best-hits-order", {
                method: "POST", headers: { "Content-Type": "application/json", "X-Editor-Token": config.token },
                body: JSON.stringify({ order, version: config.version, gallery: config.gallery || "photography-best-hits.html" })
            });
            const result = await response.json();
            if (!response.ok) throw new Error(result.error || "The order could not be saved.");
            config.version = result.version;
            savedOrder = [...order];
            saving = false;
            updateControls("Saved to your website files");
        } catch (error) {
            saving = false;
            updateControls(error.message);
        }
    });
    window.addEventListener("beforeunload", event => {
        if (dirty()) { event.preventDefault(); event.returnValue = ""; }
    });
    updateControls();
})();
