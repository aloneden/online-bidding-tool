const formatter = new Intl.NumberFormat(undefined, {
  minimumFractionDigits: 0,
  maximumFractionDigits: 2,
});

function amount(value) {
  if (value === null || value === undefined || Number.isNaN(Number(value))) {
    return "—";
  }
  return formatter.format(Number(value));
}

function timeLabel(value) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleTimeString([], { hour: "numeric", minute: "2-digit" });
}

function textCell(text, className = "") {
  const cell = document.createElement("td");
  if (className) cell.className = className;
  cell.textContent = text;
  return cell;
}

function renderResults(data) {
  const summary = data.summary;
  const collectsValues = Boolean(data.auction.collect_values);
  document.getElementById("stat-count").textContent = summary.count;
  document.getElementById("stat-high-bid").textContent = amount(summary.highest_bid);
  document.getElementById("stat-payment").textContent = amount(summary.payment);
  document.getElementById("stat-winner").textContent = summary.winner_name || "—";
  document.getElementById("stat-winner-value").textContent = amount(summary.winner_value);
  document.getElementById("stat-winner-utility").textContent = amount(summary.winner_utility);
  document.getElementById("stat-winner-value").closest("div").hidden = !collectsValues;
  document.getElementById("stat-winner-utility").closest("div").hidden = !collectsValues;

  const winnerNote = document.getElementById("winner-note");
  if (!summary.count) {
    winnerNote.textContent = "Waiting for the first bid.";
    winnerNote.className = "winner-note muted";
  } else if (summary.winner_count > 1) {
    winnerNote.textContent = `${summary.winner_count} students are tied for the highest bid at ${amount(summary.highest_bid)}.`;
    winnerNote.className = "winner-note warning";
  } else if (collectsValues) {
    winnerNote.textContent = `${summary.winner_name} wins this ${data.auction.auction_type_label.toLowerCase()} auction, pays ${amount(summary.payment)}, and has utility ${amount(summary.winner_utility)}.`;
    winnerNote.className = "winner-note";
  } else {
    winnerNote.textContent = `${summary.winner_name} wins this ${data.auction.auction_type_label.toLowerCase()} auction and pays ${amount(summary.payment)}.`;
    winnerNote.className = "winner-note";
  }

  document.getElementById("value-heading").hidden = !collectsValues;
  const tbody = document.getElementById("bids-body");
  tbody.replaceChildren();
  if (!data.bids.length) {
    const row = document.createElement("tr");
    const cell = document.createElement("td");
    cell.colSpan = collectsValues ? 4 : 3;
    cell.className = "empty-row";
    cell.textContent = "No bids yet.";
    row.append(cell);
    tbody.append(row);
  } else {
    for (const bid of data.bids) {
      const row = document.createElement("tr");
      if (bid.is_highest) row.className = "highest";
      row.append(textCell(bid.name, "name-cell"));
      if (collectsValues) {
        row.append(textCell(amount(bid.value), "number-cell"));
      }
      row.append(textCell(amount(bid.bid), "number-cell"), textCell(timeLabel(bid.updated_at)));
      tbody.append(row);
    }
  }

  document.getElementById("updated-at").textContent = `Updated ${timeLabel(new Date().toISOString())}`;
}

async function refreshResults() {
  try {
    const response = await fetch(window.RESULTS_ENDPOINT, { cache: "no-store" });
    if (!response.ok) return;
    renderResults(await response.json());
  } catch {
    // Keep the last good result on screen if the network blips.
  }
}

function setupShareControls() {
  const input = document.getElementById("student-link");
  const qr = document.getElementById("qr-code");
  const openLink = document.getElementById("open-student-link");
  const copyButton = document.getElementById("copy-link");

  function syncQr() {
    const value = input.value.trim();
    qr.src = `/qr.svg?data=${encodeURIComponent(value)}`;
    openLink.href = value || "#";
  }

  input.addEventListener("input", syncQr);
  copyButton.addEventListener("click", async () => {
    input.select();
    try {
      await navigator.clipboard.writeText(input.value);
      copyButton.textContent = "Copied";
      setTimeout(() => {
        copyButton.textContent = "Copy link";
      }, 1200);
    } catch {
      document.execCommand("copy");
    }
  });
}

document.addEventListener("DOMContentLoaded", () => {
  setupShareControls();
  renderResults(window.INITIAL_RESULTS);
  setInterval(refreshResults, 2000);
});
