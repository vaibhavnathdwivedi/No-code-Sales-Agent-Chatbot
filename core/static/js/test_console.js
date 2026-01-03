function getCookie(name) {
    let cookieValue = null;
    if (document.cookie && document.cookie !== "") {
        const cookies = document.cookie.split(";");
        for (let i = 0; i < cookies.length; i++) {
            const cookie = cookies[i].trim();
            if (cookie.substring(0, name.length + 1) === name + "=") {
                cookieValue = decodeURIComponent(cookie.substring(name.length + 1));
                break;
            }
        }
    }
    return cookieValue;
}

function renderMessages(container, messages) {
    container.innerHTML = "";
    messages.forEach((msg) => {
        const wrapper = document.createElement("div");
        wrapper.classList.add("chat-message", msg.sender);
        const bubble = document.createElement("div");
        bubble.classList.add("chat-bubble");
        bubble.textContent = msg.content;
        wrapper.appendChild(bubble);
        container.appendChild(wrapper);
    });
    container.scrollTop = container.scrollHeight;
}

window.addEventListener("DOMContentLoaded", () => {
    const form = document.getElementById("chat-form");
    const input = document.getElementById("message-input");
    const sessionInput = document.getElementById("session-id");
    const messagesContainer = document.getElementById("chat-messages");

    if (!form || !input || !messagesContainer) {
        return;
    }

    const apiUrl = form.dataset.apiUrl;
    const csrftoken = getCookie("csrftoken");

    form.addEventListener("submit", async (event) => {
        event.preventDefault();
        const text = input.value.trim();
        if (!text) {
            return;
        }

        const payload = {
            message: text,
            session_id: sessionInput.value || null,
        };

        try {
            const response = await fetch(apiUrl, {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-CSRFToken": csrftoken || "",
                },
                body: JSON.stringify(payload),
            });

            if (!response.ok) {
                console.error("Failed to send message", await response.text());
                return;
            }

            const data = await response.json();
            if (data.session_id) {
                sessionInput.value = data.session_id;
            }
            if (Array.isArray(data.messages)) {
                renderMessages(messagesContainer, data.messages);
            }
            input.value = "";
        } catch (error) {
            console.error("Error sending message", error);
        }
    });
});
