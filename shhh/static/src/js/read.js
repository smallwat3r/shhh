const status = {
  INVALID: "invalid",
  EXPIRED: "expired",
  SUCCESS: "success",
  ERROR: "error"
}

readSecretForm.addEventListener("submit", (e) => {
  e.preventDefault();

  decryptBtn.classList.add("is-loading");

  let headers = new Headers([
    ["Content-Type", "application/json"],
    ["Accept", "application/json"],
  ]);
  let body = JSON.stringify(Object.fromEntries(new FormData(readSecretForm)));

  readSecretFs.setAttribute("disabled", "disabled");  // lock form

  fetch(readSecretForm.getAttribute("action"), {
    method: readSecretForm.getAttribute("method"),
    headers: headers,
    body: body,
    cache: "no-store",
  })
    .then((res) => res.json())
    .then((data) => {
      switch (data.response.status) {
        case status.INVALID:
          errorResponseHandler(data.response.msg, "is-danger");
          readSecretFs.removeAttribute("disabled");  // let user retry
          break;
        case status.EXPIRED:
          errorResponseHandler(data.response.msg, "is-warning");
          break;
        case status.SUCCESS:
          successResponseHandler(data);
          makeCopyable();
          break;
        case status.ERROR:
          errorResponseHandler(data.response.details, "is-danger");
          readSecretFs.removeAttribute("disabled");  // let user retry
          break;
      }
    });
});

function successResponseHandler(data) {
  let content = notificationSecretTemplate.content.cloneNode(true);
  notification.innerHTML = "";
  notification.appendChild(content);
  decryptBtn.classList.remove("is-loading");
  passphrase.value = "";
  notificationSecretContent.textContent = data.response.msg;
  feather.replace();
}

function errorResponseHandler(message, notification_type) {
  let content = notificationTemplate.content.cloneNode(true);
  notification.innerHTML = "";
  notification.appendChild(content);
  notificationContent.parentNode.classList.add(notification_type);
  decryptBtn.classList.remove("is-loading");
  passphrase.value = "";
  notificationContent.textContent = message;
}

function makeCopyable() {
  copy.addEventListener("click", (e) => {
    e.preventDefault();
    copy.classList.remove("pop");
    let range = document.createRange();
    range.selectNode(notificationSecretContent);
    window.getSelection().removeAllRanges();
    window.getSelection().addRange(range);
    document.execCommand("copy");
    copy.classList.add("pop");
  });
}
