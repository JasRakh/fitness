(function () {
    var reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    if (reduced || !window.anime || !window.anime.animate) {
        return;
    }
    var animate = window.anime.animate;
    var stagger = window.anime.stagger;
    var onScroll = window.anime.onScroll;

    document.documentElement.classList.add("anim");

    animate("[data-hero]", {
        opacity: [0, 1],
        translateY: [24, 0],
        duration: 700,
        delay: stagger(120),
        ease: "outQuad",
    });

    document.querySelectorAll("[data-reveal]").forEach(function (el) {
        animate(el, {
            opacity: [0, 1],
            translateY: [20, 0],
            duration: 600,
            ease: "outQuad",
            autoplay: onScroll({ target: el, enter: "bottom-=60 top" }),
        });
    });
})();
