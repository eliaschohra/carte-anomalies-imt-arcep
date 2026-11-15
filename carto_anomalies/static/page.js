/* Pages de lecture : onglets pilotés par l'adresse (#id), formules KaTeX,
   et ouverture automatique des références quand on clique sur une citation. */
"use strict";

(function () {
  const liens = [...document.querySelectorAll(".onglets-page a")];
  const panneaux = [...document.querySelectorAll(".panneau")];
  if (!panneaux.length) return;

  function montrer(id, defiler) {
    if (!panneaux.some((p) => p.dataset.panneau === id)) id = panneaux[0].dataset.panneau;
    panneaux.forEach((p) => { p.hidden = p.dataset.panneau !== id; });
    liens.forEach((a) => a.classList.toggle("actif", a.dataset.onglet === id));
    if (defiler) {
      const haut = document.querySelector(".onglets-page").getBoundingClientRect().top + window.scrollY - 52;
      window.scrollTo({ top: Math.min(window.scrollY, haut), behavior: "instant" });
    }
  }

  function depuisAdresse(defiler) {
    const h = decodeURIComponent(location.hash.slice(1));
    // Un lien vers une citation (#ref-...) ouvre les références sans changer d'onglet.
    if (h.startsWith("ref-")) {
      const d = document.querySelector("details.refs");
      if (d) d.open = true;
      return;
    }
    montrer(h, defiler);
  }

  window.addEventListener("hashchange", () => depuisAdresse(true));
  depuisAdresse(false);

  document.querySelectorAll(".math").forEach((el) => {
    try {
      katex.render(el.textContent, el, { displayMode: el.classList.contains("display"), throwOnError: false });
    } catch (e) { /* on laisse le texte brut */ }
  });
})();
