// Salesbot Platform - embeddable widget
// This script is loaded via a <script> tag with global salesbotConfig

(function () {
  console.log('[Widget] Initializing...');
  try {
    // Use global config if available, otherwise fall back to script tag attributes
    var config = window.salesbotConfig || {};
    
    // Get bot ID from config or script tag
    var botPublicId = config.botId || '';
    if (!botPublicId) {
      // Fallback to script tag if not in config
      var currentScript = document.currentScript || (function () {
        var scripts = document.getElementsByTagName('script');
        return scripts[scripts.length - 1];
      })();
      
      if (currentScript) {
        botPublicId = currentScript.getAttribute('data-bot-id') || '';
      }
    }

    if (!botPublicId) {
      console.error('[Widget] Bot ID not found. Please provide a bot ID in salesbotConfig or data-bot-id attribute.');
      return;
    }
    console.log('[Widget] botPublicId:', botPublicId);

    // Use configured API base URL or fall back to current origin
    var apiBaseUrl = config.apiBaseUrl || window.location.origin;
    console.log('[Widget] API Base URL:', apiBaseUrl);

    var chatEndpoint = apiBaseUrl + '/api/widget/chat/';
    var leadEndpoint = apiBaseUrl + '/api/widget/lead/';
    var csrfToken = config.csrfToken || '';
    var storageKey = 'salesbot_session_' + botPublicId;

    var sessionKey = null;
    var widgetColor = '#2563eb';
    var widgetAlignment = 'right';
    var brandName = 'Chat with us';
    var botAvatar = null;
    try {
      sessionKey = window.localStorage.getItem(storageKey);
    } catch (e) {
      sessionKey = null;
    }

    // Minimal styles, namespaced to avoid conflicts
    var style = document.createElement('style');
    style.textContent = [
      ':root { --sbp-primary-color: #2563eb; }',
      '.sbp-widget-bubble { position: fixed; right: 20px; bottom: 20px; width: 52px; height: 52px; border-radius: 999px; background:var(--sbp-primary-color, #2563eb); color:#fff; display:flex; align-items:center; justify-content:center; font-size:26px; cursor:pointer; box-shadow:0 4px 10px rgba(0,0,0,0.25); z-index:999999; }',
      '.sbp-widget-window { position: fixed; right: 20px; bottom: 80px; width: 320px; max-height: 460px; background:#ffffff; border-radius:12px; box-shadow:0 10px 25px rgba(0,0,0,0.25); display:flex; flex-direction:column; overflow:hidden; z-index:999999; font-family: system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; }',
      '.sbp-widget-header { background:#111827; color:#f9fafb; padding:8px 12px; font-size:14px; display:flex; justify-content:space-between; align-items:center; }',
      '.sbp-widget-header-title { font-weight:500; }',
      '.sbp-widget-close { cursor:pointer; font-size:18px; line-height:1; }',
      '.sbp-widget-messages { flex:1; padding:8px; overflow-y:auto; background:#f9fafb; }',
      '.sbp-widget-message { margin-bottom:6px; display:flex; }',
      '.sbp-widget-message.user { justify-content:flex-end; }',
      '.sbp-widget-message.bot { justify-content:flex-start; }',
      '.sbp-widget-bubble-inner { padding:6px 10px; border-radius:16px; max-width:75%; font-size:13px; }',
      '.sbp-widget-message.user .sbp-widget-bubble-inner { background:var(--sbp-primary-color, #2563eb); color:#f9fafb; border-bottom-right-radius:4px; }',
      '.sbp-widget-message.bot .sbp-widget-bubble-inner { background:#e5e7eb; color:#111827; border-bottom-left-radius:4px; }',
      '.sbp-widget-input { padding:6px; border-top:1px solid #e5e7eb; }',
      '.sbp-widget-input-row { display:flex; gap:4px; }',
      '.sbp-widget-input-row textarea { flex:1; resize:none; font-size:13px; padding:4px 6px; border-radius:8px; border:1px solid #d1d5db; }',
      '.sbp-widget-input-row button { border:none; background:var(--sbp-primary-color, #2563eb); color:#fff; border-radius:8px; padding:0 10px; font-size:13px; cursor:pointer; }',
      '.sbp-widget-lead { padding:6px; border-top:1px solid #e5e7eb; background:#f3f4f6; }',
      '.sbp-widget-lead label { display:block; font-size:11px; margin-top:2px; }',
      '.sbp-widget-lead input { width:100%; border-radius:6px; border:1px solid #d1d5db; padding:3px 5px; font-size:12px; margin-bottom:4px; }',
      '.sbp-widget-lead button { border:none; background:#16a34a; color:#fff; border-radius:6px; padding:4px 8px; font-size:12px; cursor:pointer; }',
      '@media (max-width: 480px) { .sbp-widget-window { right: 8px; left: 8px; width:auto; } .sbp-widget-bubble { right: 16px; bottom: 16px; } }'
    ].join('\n');
    document.head.appendChild(style);

    var bubble = document.createElement('div');
    bubble.className = 'sbp-widget-bubble';
    bubble.innerHTML = '<span>💬</span>';

    var win = document.createElement('div');
    win.className = 'sbp-widget-window';
    win.style.display = 'none';

    var header = document.createElement('div');
    header.className = 'sbp-widget-header';
    var title = document.createElement('div');
    title.className = 'sbp-widget-header-title';
    title.textContent = brandName;
    var closeBtn = document.createElement('div');
    closeBtn.className = 'sbp-widget-close';
    closeBtn.textContent = '×';
    header.appendChild(title);
    header.appendChild(closeBtn);

    var messagesEl = document.createElement('div');
    messagesEl.className = 'sbp-widget-messages';
    var leadBubbleShown = false;
    var leadBubbleEl = null;
    var requireContactPending = false;

    var inputWrap = document.createElement('div');
    inputWrap.className = 'sbp-widget-input';
    var inputRow = document.createElement('div');
    inputRow.className = 'sbp-widget-input-row';
    var textarea = document.createElement('textarea');
    textarea.rows = 2;
    textarea.placeholder = 'Type a message…';
    var sendBtn = document.createElement('button');
    sendBtn.textContent = 'Send';
    inputRow.appendChild(textarea);
    inputRow.appendChild(sendBtn);
    inputWrap.appendChild(inputRow);

    var leadWrap = document.createElement('div');
    leadWrap.className = 'sbp-widget-lead';
    leadWrap.style.display = 'none';
    leadWrap.innerHTML = '<div style="font-size:11px;margin-bottom:4px;">Please share your details to proceed:</div>';
    var nameInput = document.createElement('input');
    nameInput.placeholder = 'Name *';
    nameInput.required = true;
    var emailInput = document.createElement('input');
    emailInput.placeholder = 'Email *';
    emailInput.required = true;
    var phoneInput = document.createElement('input');
    phoneInput.placeholder = 'Phone *';
    phoneInput.required = true;
    var roleInput = document.createElement('input');
    roleInput.placeholder = 'Role/type (optional)';
    var budgetInput = document.createElement('input');
    budgetInput.placeholder = 'Budget (optional)';
    var locationInput = document.createElement('input');
    locationInput.placeholder = 'Location (optional)';
    var leadBtn = document.createElement('button');
    leadBtn.textContent = 'Send details';
    leadWrap.appendChild(nameInput);
    leadWrap.appendChild(emailInput);
    leadWrap.appendChild(phoneInput);
    leadWrap.appendChild(roleInput);
    leadWrap.appendChild(budgetInput);
    leadWrap.appendChild(locationInput);
    leadWrap.appendChild(leadBtn);

    win.appendChild(header);
    win.appendChild(messagesEl);
    win.appendChild(inputWrap);
    win.appendChild(leadWrap);

    function applyBranding(data) {
      try {
        if (data && typeof data.widget_color === 'string' && data.widget_color) {
          widgetColor = data.widget_color;
          document.documentElement.style.setProperty('--sbp-primary-color', widgetColor);
        }
        if (data && typeof data.brand_name === 'string' && data.brand_name) {
          brandName = data.brand_name;
          title.textContent = brandName;
        }
        if (data && typeof data.widget_alignment === 'string') {
          var v = data.widget_alignment.toLowerCase();
          if (v === 'left' || v === 'right') {
            widgetAlignment = v;
          }
        }
        if (data && typeof data.bot_avatar === 'string' && data.bot_avatar) {
          botAvatar = data.bot_avatar;
          try {
            bubble.innerHTML = '<img src="' + botAvatar + '" alt="" style="width:60%;height:60%;border-radius:999px;object-fit:cover;" />';
          } catch (_) {}
        }
        if (widgetAlignment === 'left') {
          bubble.style.left = '20px';
          bubble.style.right = 'auto';
          win.style.left = '20px';
          win.style.right = 'auto';
        } else {
          bubble.style.right = '20px';
          bubble.style.left = 'auto';
          win.style.right = '20px';
          win.style.left = 'auto';
        }
      } catch (e) {
        // Branding is best-effort only.
      }
    }

    function __appendAndStart() {
      document.body.appendChild(bubble);
      document.body.appendChild(win);
      console.log('[Widget] DOM elements appended');
      // Start greeting after elements exist in DOM
      try { greet(); } catch (e) { console.error('[Widget] greet failed:', e); }
    }

    if (document.readyState === 'loading' || !document.body) {
      document.addEventListener('DOMContentLoaded', __appendAndStart);
    } else {
      __appendAndStart();
    }

    function renderMessages(messages) {
      messagesEl.innerHTML = '';
      messages.forEach(function (m) {
        var row = document.createElement('div');
        row.className = 'sbp-widget-message ' + (m.sender === 'user' ? 'user' : 'bot');
        var bubbleInner = document.createElement('div');
        bubbleInner.className = 'sbp-widget-bubble-inner';
        bubbleInner.textContent = m.content;
        row.appendChild(bubbleInner);
        messagesEl.appendChild(row);
      });
      messagesEl.scrollTop = messagesEl.scrollHeight;
    }

    function ensureLeadFormBubble() {
      if (leadBubbleShown) return;
      leadBubbleShown = true;
      var row = document.createElement('div');
      row.className = 'sbp-widget-message bot';
      var bubbleInner = document.createElement('div');
      bubbleInner.className = 'sbp-widget-bubble-inner';
      var form = document.createElement('form');
      form.style.display = 'block';
      var n = document.createElement('input'); n.placeholder = 'Name *'; n.required = true; n.style.width = '100%'; n.style.marginBottom = '4px';
      var e = document.createElement('input'); e.placeholder = 'Email *'; e.required = true; e.style.width = '100%'; e.style.marginBottom = '4px';
      var p = document.createElement('input'); p.placeholder = 'Phone *'; p.required = true; p.style.width = '100%'; p.style.marginBottom = '6px';
      var r = document.createElement('input'); r.placeholder = 'Role/type (optional)'; r.style.width = '100%'; r.style.marginBottom = '4px';
      var b = document.createElement('input'); b.placeholder = 'Budget (optional)'; b.style.width = '100%'; b.style.marginBottom = '4px';
      var l = document.createElement('input'); l.placeholder = 'Location (optional)'; l.style.width = '100%'; l.style.marginBottom = '6px';
      var btn = document.createElement('button'); btn.type = 'submit'; btn.textContent = 'Send details';
      form.appendChild(n); form.appendChild(e); form.appendChild(p); form.appendChild(r); form.appendChild(b); form.appendChild(l); form.appendChild(btn);
      bubbleInner.appendChild(form);
      row.appendChild(bubbleInner);
      messagesEl.appendChild(row);
      messagesEl.scrollTop = messagesEl.scrollHeight;
      leadBubbleEl = row;
      form.addEventListener('submit', async function (ev) {
        ev.preventDefault();
        if (!sessionKey) return;
        if (!n.value.trim() || !e.value.trim() || !p.value.trim()) return;
        var payload = {
          bot_public_id: botPublicId,
          session_key: sessionKey,
          name: n.value,
          email: e.value,
          phone: p.value,
          role: r.value,
          budget: b.value,
          location: l.value,
        };
        try {
          var res = await fetch(leadEndpoint, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
          if (!res.ok) return;
          var data = await res.json();
          if (data.lead_captured) {
            bubbleInner.textContent = "Thanks, we've received your details.";
            leadBubbleEl = null;
          }
        } catch (_) {}
      });
    }

    var greeted = false;
    // Fetch first message from backend (driven by training_prompt)
    async function greet() {
      if (greeted) return;
      greeted = true;
      console.log('[Widget] Greeting: requesting first message from backend');
      win.style.display = 'flex';
      try {
        var payload = {
          bot_public_id: botPublicId,
          session_key: sessionKey,
          message: '__hello__'
        };
        var res = await fetch(chatEndpoint, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(payload),
        });
        if (res.ok) {
          var data = await res.json();
          applyBranding(data);
          if (data.session_key) {
            sessionKey = data.session_key;
            try { window.localStorage.setItem(storageKey, sessionKey); } catch (e) {}
          }
          if (Array.isArray(data.messages) && data.messages.length) {
            renderMessages(data.messages);
            console.log('[Widget] Greeting loaded from backend.');
            return;
          }
        }
      } catch (e) {
        console.error('[Widget] Greeting request failed:', e);
      }
      // Fallback greeting
      renderMessages([{ sender: 'bot', content: "Hi! I'm here to help — what are you looking for?" }]);
    }
    // greet() is invoked after DOM is ready in __appendAndStart

    function toggleWindow() {
      console.log('[Widget] toggleWindow, current display:', win.style.display);
      if (win.style.display === 'none') {
        win.style.display = 'flex';
        console.log('[Widget] Opening chat window');
      } else {
        // If contact is required, show the minimal form instead of closing
        if (requireContactPending && leadWrap.style.display === 'none') {
          try { leadWrap.style.display = 'block'; } catch (_) {}
          try { messagesEl.scrollTop = messagesEl.scrollHeight; } catch (_) {}
          console.log('[Widget] Showing contact form before closing.');
          return;
        }
        win.style.display = 'none';
        console.log('[Widget] Closing chat window');
      }
    }

    bubble.addEventListener('click', function () {
      console.log('[Widget] Bubble clicked');
      toggleWindow();
    });
    closeBtn.addEventListener('click', toggleWindow);

    async function sendMessage() {
      var text = textarea.value.trim();
      if (!text) return;

      var payload = {
        bot_public_id: botPublicId,
        session_key: sessionKey,
        message: text,
      };

      textarea.value = '';

      try {
        var headers = {
          'Content-Type': 'application/json',
        };
        
        // Add CSRF token if available
        if (csrfToken) {
          headers['X-CSRFToken'] = csrfToken;
        }

        var res = await fetch(chatEndpoint, {
          method: 'POST',
          headers: headers,
          body: JSON.stringify(payload),
          credentials: 'same-origin'  // Include cookies for session
        });

        if (!res.ok) {
          renderMessages([{ sender: 'bot', content: 'Chat is currently unavailable.' }]);
          return;
        }

        var data = await res.json();
        applyBranding(data);
        if (data.session_key) {
          sessionKey = data.session_key;
          try {
            window.localStorage.setItem(storageKey, sessionKey);
          } catch (e) {}
        }
        if (Array.isArray(data.messages)) {
          renderMessages(data.messages);
        }
        // Track if contact is needed, but do not interrupt the chat UI
        requireContactPending = !!data.require_contact;
        if (leadWrap.style.display !== 'none') { leadWrap.style.display = 'none'; }
        // Toggle input enabled state based on confirmation
        if (data.lead_confirmed) {
          console.log('[Widget] Lead confirmed with contact. Disabling input.');
          textarea.disabled = true;
          sendBtn.disabled = true;
          setTimeout(function(){ win.style.display = 'none'; }, 1800);
        } else {
          // Make sure input is enabled (in case it was disabled earlier)
          if (textarea.disabled || sendBtn.disabled) {
            console.log('[Widget] Lead not confirmed. Re-enabling input.');
          }
          textarea.disabled = false;
          sendBtn.disabled = false;
          try { textarea.focus(); } catch (e) {}
        }
      } catch (e) {
        renderMessages([{ sender: 'bot', content: 'There was an error sending your message.' }]);
      }
    }

    sendBtn.addEventListener('click', function (e) {
      e.preventDefault();
      sendMessage();
    });

    textarea.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        sendMessage();
      }
    });

    leadBtn.addEventListener('click', async function (e) {
      e.preventDefault();
      if (!sessionKey) {
        return;
      }
      if (!nameInput.value.trim() || !emailInput.value.trim() || !phoneInput.value.trim()) {
        alert('Please provide your name, email, and phone number to continue.');
        return;
      }
      var payload = {
        bot_public_id: botPublicId,
        session_key: sessionKey,
        name: nameInput.value,
        email: emailInput.value,
        phone: phoneInput.value,
        role: roleInput.value,
        budget: budgetInput.value,
        location: locationInput.value,
      };

      try {
        var headers = {
          'Content-Type': 'application/json',
        };
        
        // Add CSRF token if available
        if (csrfToken) {
          headers['X-CSRFToken'] = csrfToken;
        }

        var res = await fetch(leadEndpoint, {
          method: 'POST',
          headers: headers,
          body: JSON.stringify(payload),
          credentials: 'same-origin'  // Include cookies for session
        });
        if (!res.ok) return;
        var data = await res.json();
        if (data.lead_captured) {
          leadWrap.style.display = 'none';
          requireContactPending = false;
        }
      } catch (e) {
        // Silent failure, widget should still be usable.
      }
    });
  } catch (e) {
    console.error('[Widget] Top-level error:', e);
    // Fail silently so we never break the host page.
  }
})();
