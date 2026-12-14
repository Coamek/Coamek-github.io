(() => {
    const page = document.querySelector(".photography-page");
    if (!page) return;

    const gap = 14;
    const galleries = [];

    // Keep photographs in sequence and balance complete rows within each collection.
    page.querySelectorAll(".case-main > .case-section, .photo-subsection, .photo-game").forEach(section => {
        const sources = [...section.children].filter(child => child.matches(".case-gallery"));
        const figures = sources.flatMap(source => [...source.querySelectorAll("figure")]);
        if (!figures.length) return;
        const gallery = sources[0];
        gallery.replaceChildren(...figures);
        sources.slice(1).forEach(source => source.remove());
        gallery.classList.remove("instagram-gallery");
        gallery.classList.add("photo-flow");

        const ratios = figures.map(figure => {
            const image = figure.querySelector("img");
            const width = Number(image?.getAttribute("width")) || image?.naturalWidth || 1;
            const height = Number(image?.getAttribute("height")) || image?.naturalHeight || 1;
            figure.dataset.photoOrientation = width > height ? "horizontal" : "vertical";
            return width / height;
        });
        galleries.push({ element: gallery, figures, ratios, width: 0, columns: 0 });
    });

    function planRows(ratios, width, columns) {
        if (columns === 1) return ratios.map((_, index) => [index]);
        const targetHeight = (width - gap * (columns - 1)) / (columns * 3 / 4);
        const costs = Array(ratios.length + 1).fill(Infinity);
        const lengths = [];
        costs[ratios.length] = 0;

        // Plan the final row together with the rest, avoiding an oversized leftover photo.
        for (let start = ratios.length - 1; start >= 0; start--) {
            let total = 0;
            for (let count = 1; count <= Math.min(columns * 2, ratios.length - start); count++) {
                total += ratios[start + count - 1];
                if (count === 1 && ratios.length > 1) continue;
                const height = (width - gap * (count - 1)) / total;
                if (height <= 0) continue;
                const difference = Math.log(height / targetHeight);
                const cost = count * difference * difference + costs[start + count];
                if (cost < costs[start]) {
                    costs[start] = cost;
                    lengths[start] = count;
                }
            }
        }

        const rows = [];
        for (let start = 0; start < ratios.length;) {
            const count = lengths[start] || 1;
            rows.push(Array.from({ length: count }, (_, offset) => start + offset));
            start += count;
        }
        return rows;
    }

    function layout() {
        galleries.forEach(gallery => {
            const width = gallery.element.clientWidth;
            const columns = Number(getComputedStyle(gallery.element).getPropertyValue("--gallery-columns")) || 4;
            if (!width || (gallery.width === width && gallery.columns === columns)) return;
            gallery.width = width;
            gallery.columns = columns;
            const focused = gallery.element.contains(document.activeElement) ? document.activeElement : null;
            const rows = planRows(gallery.ratios, width, columns).map(indices => {
                const row = document.createElement("div");
                row.className = "photo-row";
                const total = indices.reduce((sum, index) => sum + gallery.ratios[index], 0);
                indices.forEach(index => {
                    gallery.figures[index].style.setProperty("--photo-share", String(100 * gallery.ratios[index] / total));
                    row.append(gallery.figures[index]);
                });
                return row;
            });
            gallery.element.replaceChildren(...rows);
            gallery.element.dataset.layoutReady = "true";
            focused?.focus({ preventScroll: true });
        });
    }

    let frame;
    function scheduleLayout() {
        cancelAnimationFrame(frame);
        frame = requestAnimationFrame(layout);
    }
    page.addEventListener("photography:refresh", event => {
        const gallery = galleries.find(item => item.element === event.target);
        if (!gallery) return;
        gallery.figures = [...gallery.element.querySelectorAll("figure")];
        gallery.ratios = gallery.figures.map(figure => {
            const image = figure.querySelector("img");
            return Number(image.getAttribute("width")) / Number(image.getAttribute("height"));
        });
        gallery.width = 0;
        scheduleLayout();
    });
    layout();
    window.addEventListener("resize", scheduleLayout);
    if ("ResizeObserver" in window) {
        const observer = new ResizeObserver(scheduleLayout);
        galleries.forEach(gallery => observer.observe(gallery.element));
    }
})();
