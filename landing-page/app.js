"use strict";

const preview = document.querySelector("#preview");
const frameLabel = document.querySelector("#current-frame");
const frames = [...document.querySelectorAll("[data-frame]")];

for (const button of frames) {
  button.addEventListener("click", () => {
    for (const item of frames) {
      item.setAttribute("aria-pressed", String(item === button));
    }
    const image = button.querySelector("img");
    const {frame, time, alt} = button.dataset;
    preview.src = image.src;
    preview.alt = alt;
    frameLabel.textContent = `F.${frame.padStart(3, "0")} · ${time}`;
  });
}
