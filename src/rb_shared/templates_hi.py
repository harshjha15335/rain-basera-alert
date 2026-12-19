"""Fixed Hindi text: button labels, bot replies and callback_data formats.

Callback data stays far below Telegram's 64-byte cap and never carries a task token:
the tokens live in IncidentsTable.

    a|{incident_id}|{attempt}   volunteer: on my way
    n|{incident_id}|{attempt}   volunteer: can't
    d|{incident_id}             volunteer: delivered
    c|{shelter_id}|{count}      staff: confirm the parsed bed count
    e|{shelter_id}              staff: edit (show the quick buttons)
    b|{shelter_id}|{0|1|6}      staff: quick button 0 / 1-5 / 6+ (stored as the lower bound)
"""

from __future__ import annotations

# Volunteer buttons
BTN_ACK = "🚶 On my way / रास्ते में हूँ"
BTN_DECLINE = "❌ Can't / नहीं आ सकता"
BTN_DELIVERED = "📦 Delivered / पहुँचा दिया"

# Staff buttons
BTN_CONFIRM = "✅ सही: {count} बेड"
BTN_EDIT = "✏️ बदलें"
# label -> stored value. "1-5" and "6+" store the lower bound: enough to tell full from not full.
QUICK_BUCKETS = (("0 (भरा)", 0), ("1–5", 1), ("6+", 6))

# Bot replies
START_REPLY = (
    "नमस्ते! यह Rain Basera Alert है (डेमो, सिम्युलेटेड डेटा)।\n"
    "आपका chat id: {chat_id}\n"
    "आयोजक इसे स्वयंसेवक या आश्रय-स्टाफ सूची में जोड़ेंगे।"
)
VOICE_RECEIVED = "🎙️ आपका संदेश मिला, समझ रहे हैं…"
VOICE_TOO_LONG = "🙏 कृपया {limit} सेकंड से छोटा संदेश भेजें, जैसे: “अभी 3 बेड खाली हैं”।"
UNKNOWN_STAFF = "🙏 यह नंबर किसी आश्रय से जुड़ा नहीं है। कृपया आयोजक से संपर्क करें।"
ASK_CONFIRM = "मैंने सुना: “{transcript}”\nखाली बेड: {count}. क्या यह सही है?"
ASK_QUICK = "🙏 संख्या समझ नहीं आई{heard}. कृपया खाली बेड चुनें:"
ASK_QUICK_TOO_MANY = "🙏 {count} बेड इस आश्रय की क्षमता ({capacity}) से ज़्यादा है। कृपया दोबारा चुनें:"
BEDS_SAVED = "✅ दर्ज हुआ: {name} में {count} खाली बेड।"
NOT_YOUR_SHELTER = "🙏 यह आश्रय आपके नंबर से जुड़ा नहीं है।"
STALE_NUDGE = "⏰ {name}: आपकी पिछली रिपोर्ट 6 घंटे से पुरानी है। कृपया अभी खाली बेड बताएँ (वॉइस नोट या बटन)।"

ACK_THANKS = "🙏 धन्यवाद! पहुँचने के बाद “📦 Delivered” दबाएँ।"
DECLINE_THANKS = "ठीक है, अगले स्वयंसेवक को भेज रहे हैं।"
DELIVERED_THANKS = "🙏 धन्यवाद! घटना बंद कर दी गई है।"
TAKEN_BY_OTHER = "यह अनुरोध अब किसी और के पास है।"
ALREADY_YOURS = "✅ यह अनुरोध पहले से आपके पास है। पहुँचने के बाद “📦 Delivered” दबाएँ।"
ALREADY_DELIVERED = "✅ डिलीवरी पहले ही दर्ज हो चुकी है। धन्यवाद!"
REQUEST_EXPIRED = "⌛ यह अनुरोध समाप्त हो चुका है।"

DELIVER_PROMPT = "📦 {zone}: पहुँचकर सामान/मदद देने के बाद यह बटन दबाएँ।"
COORDINATOR_ALERT = (
    "🚨 {zone}: 3 स्वयंसेवकों में से किसी ने जवाब नहीं दिया (ESCALATED_UNCLAIMED)।\nघटना: {incident_id}\n{brief}"
)
DEMO_TAG = "[DEMO MODE] "


def ack_data(incident_id: str, attempt: int) -> str:
    return f"a|{incident_id}|{attempt}"


def decline_data(incident_id: str, attempt: int) -> str:
    return f"n|{incident_id}|{attempt}"


def delivered_data(incident_id: str) -> str:
    return f"d|{incident_id}"


def confirm_data(shelter_id: str, count: int) -> str:
    return f"c|{shelter_id}|{count}"


def edit_data(shelter_id: str) -> str:
    return f"e|{shelter_id}"


def quick_data(shelter_id: str, value: int) -> str:
    return f"b|{shelter_id}|{value}"


# Dispatch brief (DispatchBriefFn). TEMPLATE_HI is the fallback whenever Bedrock is skipped,
# fails, times out or writes something the validator rejects. It must pass the same validator.
LEVEL_HI = {
    "SEVERE": "भीषण शीतलहर",
    "COLD_WAVE": "शीतलहर",
    "NORMAL": "कड़ाके की ठंड",  # PRE_ALERT trips: cold, but not an IMD cold wave
    "UNKNOWN": "ठंड",
}
DEMO_PREFIX_HI = "डेमो अभ्यास: "
TEMPLATE_HI = (
    "{zone} के सभी {count} रैन बसेरे भर चुके हैं (0 खाली बेड)। "
    "आज रात न्यूनतम तापमान {tmin}°C है, {level}। "
    "कृपया कंबल लेकर तुरंत पहुँचें और बाहर सो रहे लोगों की मदद करें।"
)
