// The function pages this browser last opened, offered in "Compare with function". Kept in
// localStorage, per account, and never sent anywhere. A browser that blocks storage, or
// holds something else under the key, gets no suggestions and nothing else changes.
(function () {
    const list = document.getElementById("recent_functions");
    if (!list) {
        return;
    }
    const current = Number(list.dataset.function);
    const key = "mcritweb.recentFunctions." + list.dataset.user;
    let recent = [];
    try {
        const stored = JSON.parse(window.localStorage.getItem(key));
        if (Array.isArray(stored)) {
            recent = stored.filter(function (item) {
                return item && Number.isInteger(item.id) && item.id !== current;
            });
        }
    } catch (error) {
        // blocked, or not JSON
    }
    recent.forEach(function (item) {
        const option = document.createElement("option");
        option.value = item.id;
        option.label = String(item.label);
        list.appendChild(option);
    });
    // a query's functions have negative ids and nothing to compare them against
    if (current >= 0) {
        recent.unshift({id: current, label: list.dataset.label.trim()});
        try {
            window.localStorage.setItem(key, JSON.stringify(recent.slice(0, 8)));
        } catch (error) {
            // blocked or full
        }
    }
})();
