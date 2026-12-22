/* Microsoft Clarity loader (community/clarity.py). Drawn only on pages where
   Clarity may load; the project ID comes from this tag's data attribute, so
   no inline script is needed and the Content-Security-Policy stays strict.
   Strict masking is set on <body> (data-clarity-mask="True"). */
(function () {
  "use strict";
  var me = document.currentScript;
  var id = me && me.getAttribute("data-clarity-id");
  if (!id || !/^[a-z0-9]{8,12}$/.test(id)) {
    return;
  }
  window.clarity =
    window.clarity ||
    function () {
      (window.clarity.q = window.clarity.q || []).push(arguments);
    };
  // Nothing for advertising (D-PRIVACY-POLICY): use of the pages only.
  window.clarity("consentv2", { ad_Storage: "denied", analytics_Storage: "granted" });
  var tag = document.createElement("script");
  tag.async = true;
  tag.src = "https://www.clarity.ms/tag/" + id;
  document.head.appendChild(tag);
})();
