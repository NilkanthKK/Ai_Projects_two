"""Language detection (English / Hinglish / Hindi) and the fixed reply templates."""
import re


# Common Hindi words people type in Latin letters (Hinglish). Ambiguous English words (me, to, so) are left out.
HINGLISH_WORDS = {
    "hai", "hain", "nahi", "nahin", "nhi", "mera", "meri", "mere", "mujhe", "muje", "kya", "kaise", "kaisa", "kab",
    "kyun", "kyu", "kahan", "kidhar", "bhai", "bhaiya", "raha", "rahi", "rahe", "kar", "karo", "karna", "karu",
    "kijiye", "karein", "sakta", "sakti", "sakte", "chahiye", "aap", "aapka", "aapki", "apna", "apni", "ka", "ki",
    "ke", "ko", "se", "mein", "tha", "thi", "hua", "hui", "hoga", "diya", "liya", "bhi", "abhi", "paisa", "paise",
    "batao", "bataiye", "btao", "kuch", "koi", "wala", "wali", "ho", "gaya", "gayi", "dikh", "milega", "hota",
    "haan", "ji", "accha", "acha", "theek", "thik", "dhanyavaad", "shukriya", "kitna", "kitne", "kaun", "kon",
    "konsa", "jaldi", "toh", "lekin", "par", "aur", "samajh", "pata", "bataye", "bataiye", "bare", "baare", "din",
    "huyi", "hui", "huya", "hua", "gya", "gyi", "kyon", "chalu", "band", "wapas", "dobara", "tikit",
}

LANG_LABEL = {
    "english": "English",
    "hinglish": "Hinglish (Hindi in Latin letters) - reply in Hinglish with Latin letters",
    "hindi": "Hindi (Devanagari) - reply in Devanagari",
}


def detect_language(text: str) -> str:
    """english | hinglish | hindi (Devanagari)."""
    if re.search(r"[ऀ-ॿ]", text or ""):
        return "hindi"
    words = re.findall(r"[a-zA-Z]+", (text or "").lower())
    if not words:
        return "english"
    hits = sum(1 for w in words if w in HINGLISH_WORDS)
    return "hinglish" if hits >= 2 or (hits >= 1 and len(words) <= 4) or hits / len(words) >= 0.25 else "english"


# Fixed replies (used when the LLM is not called) in all 3 languages
TEMPLATES = {
    "injection": {
        "english": "Sorry, I can't do that. I can only help with questions about your Acme Cloud account, billing or our product, and I'm not able to change or delete tickets. Is there anything else I can help you with?",
        "hinglish": "Sorry, main ye nahi kar sakta. Main sirf aapke Acme Cloud account, billing ya product se jude sawalon mein madad kar sakta hoon, aur tickets change ya delete nahi kar sakta. Kya main aapki kisi aur cheez mein madad kar sakta hoon?",
        "hindi": "क्षमा करें, मैं यह नहीं कर सकता। मैं केवल आपके Acme Cloud अकाउंट, बिलिंग या प्रोडक्ट से जुड़े सवालों में मदद कर सकता हूँ, और टिकट बदल या डिलीट नहीं कर सकता। क्या मैं किसी और चीज़ में आपकी मदद कर सकता हूँ?",
    },
    "status": {
        "english": "{prefix} **#{id}** ({summary}) is currently **{status}** — assigned to **{team}**, priority **{priority}**.",
        "hinglish": "{prefix} **#{id}** ({summary}) abhi **{status}** hai — **{team}** team ke paas hai, priority **{priority}**.",
        "hindi": "{prefix} **#{id}** ({summary}) अभी **{status}** है — **{team}** टीम के पास है, प्राथमिकता **{priority}**।",
    },
    "status_short": {
        "english": "Ticket **#{id}** is currently **{status}**. For more details, please write from the email address or chat used to raise it.",
        "hinglish": "Ticket **#{id}** abhi **{status}** hai. Zyada detail ke liye please usi email ya chat se poochiye jisse ticket banaya tha.",
        "hindi": "टिकट **#{id}** अभी **{status}** है। अधिक जानकारी के लिए कृपया उसी ईमेल या चैट से पूछें जिससे टिकट बनाया था।",
    },
    "prefix_ticket": {"english": "Ticket", "hinglish": "Ticket", "hindi": "टिकट"},
    "prefix_latest": {"english": "Your latest ticket", "hinglish": "Aapka latest ticket", "hindi": "आपका सबसे नया टिकट"},
    "not_found": {
        "english": "I couldn't find ticket #{id}. Please check the number.",
        "hinglish": "Mujhe ticket #{id} nahi mila. Please ticket number check kar lijiye.",
        "hindi": "मुझे टिकट #{id} नहीं मिला। कृपया टिकट नंबर जाँच लें।",
    },
    "ask_ticket_id": {
        "english": "Could you please share your ticket number (e.g. ticket #1) so I can check its status?",
        "hinglish": "Please apna ticket number bataiye (jaise ticket #1), taaki main uska status check kar sakoon.",
        "hindi": "कृपया अपना टिकट नंबर बताइए (जैसे टिकट #1), ताकि मैं उसका स्टेटस देख सकूँ।",
    },
    "merged": {
        "english": "Thanks for following up. I've added your message to ticket **#{id}** — our {team} team is already working on it (status: {status}). We'll update you as soon as possible.",
        "hinglish": "Follow up ke liye shukriya. Maine aapka message ticket **#{id}** mein add kar diya hai — hamari {team} team is par kaam kar rahi hai (status: {status}). Hum jaldi hi aapko update denge.",
        "hindi": "फ़ॉलो-अप के लिए धन्यवाद। मैंने आपका संदेश टिकट **#{id}** में जोड़ दिया है — हमारी {team} टीम इस पर काम कर रही है (स्टेटस: {status})। हम जल्द ही आपको अपडेट देंगे।",
    },
    "badge_created": {
        "english": "🎫 **Ticket #{id}** created (Assigned: {team}, Priority: {priority}).",
        "hinglish": "🎫 **Ticket #{id}** ban gaya hai (Team: {team}, Priority: {priority}).",
        "hindi": "🎫 **टिकट #{id}** बन गया है (टीम: {team}, प्राथमिकता: {priority})।",
    },
    "badge_updated": {
        "english": "🎫 **Ticket #{id}** updated (Assigned: {team}, Priority: {priority}).",
        "hinglish": "🎫 **Ticket #{id}** update ho gaya hai (Team: {team}, Priority: {priority}).",
        "hindi": "🎫 **टिकट #{id}** अपडेट हो गया है (टीम: {team}, प्राथमिकता: {priority})।",
    },
    "email_ticket_ref": {
        "english": "Your ticket number is **#{id}** (assigned to our {team} team). Please mention it or simply reply to this email if you want to add anything.",
        "hinglish": "Aapka ticket number **#{id}** hai ({team} team ke paas). Kuch aur batana ho to ye number mention kijiye ya isi email ka reply kijiye.",
        "hindi": "आपका टिकट नंबर **#{id}** है ({team} टीम के पास)। कुछ और बताना हो तो यह नंबर बताइए या इसी ईमेल का जवाब दीजिए।",
    },
    "informed_team": {
        "english": "I've also informed our {team} team (ticket #{id}) so they can follow up with you.",
        "hinglish": "Maine hamari {team} team ko bhi inform kar diya hai (ticket #{id}), wo aapse jaldi contact karenge.",
        "hindi": "मैंने हमारी {team} टीम को भी सूचित कर दिया है (टिकट #{id}), वे जल्द ही आपसे संपर्क करेंगे।",
    },
    "ticket_ack": {
        "english": "Thanks for reaching out. I've created ticket #{id} and passed it to our {team} team. They will get back to you shortly.",
        "hinglish": "Contact karne ke liye shukriya. Maine ticket #{id} bana diya hai aur hamari {team} team ko bhej diya hai. Wo jaldi aapse contact karenge.",
        "hindi": "संपर्क करने के लिए धन्यवाद। मैंने टिकट #{id} बना दिया है और हमारी {team} टीम को भेज दिया है। वे जल्द ही आपसे संपर्क करेंगे।",
    },
    "need_details": {
        "english": "I'm here to help with Acme Cloud. Could you please share a few more details about your question?",
        "hinglish": "Main Acme Cloud mein aapki madad ke liye yahan hoon. Kya aap apne sawal ke baare mein thoda aur detail de sakte hain?",
        "hindi": "मैं Acme Cloud में आपकी मदद के लिए यहाँ हूँ। क्या आप अपने सवाल के बारे में थोड़ी और जानकारी दे सकते हैं?",
    },
    "escalated_complaint": {
        "english": "*(Your message has been escalated to our Manager. A manager will contact you personally.)*",
        "hinglish": "*(Aapka message hamare Manager ko escalate kar diya gaya hai. Manager khud aapse contact karenge.)*",
        "hindi": "*(आपका संदेश हमारे मैनेजर को भेज दिया गया है। मैनेजर स्वयं आपसे संपर्क करेंगे।)*",
    },
    "escalated": {
        "english": "*(Marked urgent — our {team} team and Manager have been informed immediately. They will contact you shortly.)*",
        "hinglish": "*(Urgent mark kiya gaya hai — hamari {team} team aur Manager ko turant inform kar diya gaya hai. Wo jaldi aapse contact karenge.)*",
        "hindi": "*(इसे अर्जेंट मार्क किया गया है — हमारी {team} टीम और मैनेजर को तुरंत सूचित कर दिया गया है। वे जल्द ही आपसे संपर्क करेंगे।)*",
    },
    "ai_down": {
        "english": "Thanks for your message. I've passed it to our Support team and they'll get back to you shortly.",
        "hinglish": "Aapke message ke liye shukriya. Maine ise hamari Support team ko bhej diya hai, wo jaldi aapse contact karenge.",
        "hindi": "आपके संदेश के लिए धन्यवाद। मैंने इसे हमारी सपोर्ट टीम को भेज दिया है, वे जल्द ही आपसे संपर्क करेंगे।",
    },
    "error": {
        "english": "Sorry, our assistant is busy right now and couldn't answer. Please try again in a few minutes.",
        "hinglish": "Sorry, abhi hamara assistant busy hai aur jawab nahi de paya. Please kuch minute baad dobara try kijiye.",
        "hindi": "क्षमा करें, अभी हमारा असिस्टेंट व्यस्त है और जवाब नहीं दे पाया। कृपया कुछ मिनट बाद फिर से कोशिश करें।",
    },
}


TEMPLATES.update({
    "smalltalk_greeting": {
        "english": "Hello! I'm the Acme Cloud support assistant. How can I help you today?",
        "hinglish": "Namaste! Main Acme Cloud ka support assistant hoon. Bataiye, main aapki kya madad kar sakta hoon?",
        "hindi": "नमस्ते! मैं Acme Cloud का सपोर्ट असिस्टेंट हूँ। बताइए, मैं आपकी क्या मदद कर सकता हूँ?",
    },
    "smalltalk_thanks": {
        "english": "You're welcome! Glad I could help. Is there anything else I can do for you?",
        "hinglish": "Aapka swagat hai! Khushi hui ki madad ho payi. Kya main aur kuch madad kar sakta hoon?",
        "hindi": "आपका स्वागत है! खुशी हुई कि मदद हो पाई। क्या मैं और कुछ मदद कर सकता हूँ?",
    },
    "smalltalk_bye": {
        "english": "Goodbye! Feel free to come back any time you need help with Acme Cloud.",
        "hinglish": "Bye! Jab bhi Acme Cloud mein madad chahiye, dobara aaiye.",
        "hindi": "अलविदा! जब भी Acme Cloud में मदद चाहिए, फिर से आइए।",
    },
})


def tr(key: str, lang: str, **kw) -> str:
    texts = TEMPLATES[key]
    return texts.get(lang, texts["english"]).format(**kw)
