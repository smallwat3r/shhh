let stored = null;
try {
  stored = JSON.parse(sessionStorage.getItem("createdSecret"));
} catch {
  stored = null;
}

if (stored) {
  link.value = stored.link;
  expiresOn.textContent = stored.expiresOn;
} else {
  window.location.replace(createdSecret.getAttribute("data-redirect"));
}

copy.addEventListener("click", (_) => {
  link.select();
  link.setSelectionRange(0, 99999); // mobile
  document.execCommand("copy");
  copy.textContent = "copied";
  copy.classList.replace("is-warning", "is-primary");
});
