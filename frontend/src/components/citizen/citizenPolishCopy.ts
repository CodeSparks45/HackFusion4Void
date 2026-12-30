import type { DashboardLang } from './citizenDashboardCopy.ts'

export interface PolishCopy {
  howTitle: string
  howSteps: [
    { title: string; body: string },
    { title: string; body: string },
    { title: string; body: string },
  ]
  notifTitle: string
  notifLead: string
  needsAttention: string
  updates: string
  notifEmptyTitle: string
  notifEmptyBody: string
  notifEmptyCta: string
  confirmPrompt: string
  profileTitle: string
  profileLead: string
  nameLabel: string
  emailLabel: string
  statFiled: string
  statOpen: string
  statFixed: string
  privacyNote: string
  openCase: string
}

export const POLISH: Record<DashboardLang, PolishCopy> = {
  en: {
    howTitle: 'How reporting works',
    howSteps: [
      { title: 'Describe the problem', body: 'Write in your own language. We fill in the category and department for you.' },
      { title: 'Add the place and a photo', body: 'Share your location and a real photo of the problem so an officer can find it fast.' },
      { title: 'Follow it here', body: 'See who is working on it and when it should be fixed. Tell us if it was not.' },
    ],
    notifTitle: 'Notifications',
    notifLead: 'Updates on your complaints and messages from officers.',
    needsAttention: 'Needs your attention',
    updates: 'Updates',
    notifEmptyTitle: 'You are all caught up',
    notifEmptyBody: 'When an officer updates a complaint or needs something from you, it shows up here.',
    notifEmptyCta: 'Report an issue',
    confirmPrompt: 'Was this fixed? Confirm or dispute.',
    profileTitle: 'Your profile',
    profileLead: 'Your details and a summary of your complaints.',
    nameLabel: 'Name',
    emailLabel: 'Email',
    statFiled: 'Complaints filed',
    statOpen: 'Still open',
    statFixed: 'Fixed',
    privacyNote: 'Sensitive safety or harassment cases stay masked for your privacy.',
    openCase: 'Open',
  },
  hi: {
    howTitle: 'शिकायत कैसे दर्ज होती है',
    howSteps: [
      { title: 'समस्या बताइए', body: 'अपनी भाषा में लिखिए। श्रेणी और विभाग हम अपने आप भर देंगे।' },
      { title: 'जगह और फोटो जोड़िए', body: 'अपनी लोकेशन और समस्या की असली फोटो दीजिए ताकि अधिकारी उसे जल्दी ढूंढ सकें।' },
      { title: 'यहीं ट्रैक कीजिए', body: 'देखिए कौन काम कर रहा है और कब तक ठीक होगा। ठीक न हो तो हमें बताइए।' },
    ],
    notifTitle: 'सूचनाएँ',
    notifLead: 'आपकी शिकायतों के अपडेट और अधिकारियों के संदेश।',
    needsAttention: 'आपकी ओर से ज़रूरी',
    updates: 'अपडेट',
    notifEmptyTitle: 'सब कुछ अपडेट है',
    notifEmptyBody: 'जब कोई अधिकारी शिकायत अपडेट करेगा या आपसे कुछ चाहिए होगा, वह यहाँ दिखेगा।',
    notifEmptyCta: 'समस्या दर्ज करें',
    confirmPrompt: 'क्या यह ठीक हुआ? पुष्टि करें या आपत्ति दर्ज करें।',
    profileTitle: 'आपकी प्रोफ़ाइल',
    profileLead: 'आपका विवरण और शिकायतों का सार।',
    nameLabel: 'नाम',
    emailLabel: 'ईमेल',
    statFiled: 'दर्ज शिकायतें',
    statOpen: 'अभी खुली',
    statFixed: 'ठीक हुई',
    privacyNote: 'सुरक्षा या उत्पीड़न जैसे संवेदनशील मामलों में आपकी पहचान छिपी रहती है।',
    openCase: 'खोलें',
  },
  mr: {
    howTitle: 'तक्रार कशी नोंदवली जाते',
    howSteps: [
      { title: 'समस्या सांगा', body: 'तुमच्या भाषेत लिहा. श्रेणी आणि विभाग आम्ही आपोआप भरू.' },
      { title: 'ठिकाण आणि फोटो जोडा', body: 'तुमचे लोकेशन आणि समस्येचा खरा फोटो द्या, म्हणजे अधिकारी ती लवकर शोधू शकतील.' },
      { title: 'इथेच मागोवा घ्या', body: 'कोण काम करत आहे आणि कधीपर्यंत दुरुस्ती होईल ते पहा. दुरुस्ती झाली नसेल तर आम्हाला सांगा.' },
    ],
    notifTitle: 'सूचना',
    notifLead: 'तुमच्या तक्रारींचे अपडेट आणि अधिकाऱ्यांचे संदेश.',
    needsAttention: 'तुमच्याकडून हवे आहे',
    updates: 'अपडेट',
    notifEmptyTitle: 'सर्व अपडेट आहे',
    notifEmptyBody: 'अधिकाऱ्याने तक्रार अपडेट केली किंवा तुमच्याकडून काही हवे असेल तर ते इथे दिसेल.',
    notifEmptyCta: 'समस्या नोंदवा',
    confirmPrompt: 'हे दुरुस्त झाले का? पुष्टी करा किंवा हरकत नोंदवा.',
    profileTitle: 'तुमची प्रोफाइल',
    profileLead: 'तुमची माहिती आणि तक्रारींचा सारांश.',
    nameLabel: 'नाव',
    emailLabel: 'ईमेल',
    statFiled: 'नोंदवलेल्या तक्रारी',
    statOpen: 'अजून उघड्या',
    statFixed: 'दुरुस्त झालेल्या',
    privacyNote: 'सुरक्षा किंवा छळाच्या संवेदनशील प्रकरणांमध्ये तुमची ओळख लपवली जाते.',
    openCase: 'उघडा',
  },
  'hi-Latn': {
    howTitle: 'Shikayat kaise darj hoti hai',
    howSteps: [
      { title: 'Samasya bataiye', body: 'Apni bhasha mein likhiye. Shreni aur vibhag hum apne aap bhar denge.' },
      { title: 'Jagah aur photo jodiye', body: 'Apni location aur samasya ki asli photo dijiye taaki adhikari use jaldi dhoondh saken.' },
      { title: 'Yahin track kijiye', body: 'Dekhiye kaun kaam kar raha hai aur kab tak theek hoga. Theek na ho to humein bataiye.' },
    ],
    notifTitle: 'Soochnayein',
    notifLead: 'Aapki shikayaton ke update aur adhikariyon ke sandesh.',
    needsAttention: 'Aapki taraf se zaroori',
    updates: 'Update',
    notifEmptyTitle: 'Sab kuch update hai',
    notifEmptyBody: 'Jab koi adhikari shikayat update karega ya aapse kuch chahiye hoga, woh yahan dikhega.',
    notifEmptyCta: 'Samasya darj karein',
    confirmPrompt: 'Kya yeh theek hua? Pushti karein ya aapatti darj karein.',
    profileTitle: 'Aapki profile',
    profileLead: 'Aapka vivaran aur shikayaton ka saar.',
    nameLabel: 'Naam',
    emailLabel: 'Email',
    statFiled: 'Darj shikayatein',
    statOpen: 'Abhi khuli',
    statFixed: 'Theek hui',
    privacyNote: 'Suraksha ya utpeedan jaise sanvedansheel mamlon mein aapki pehchaan chhupi rehti hai.',
    openCase: 'Kholein',
  },
  gu: {
    howTitle: 'ફરિયાદ કેવી રીતે નોંધાય છે',
    howSteps: [
      { title: 'સમસ્યા જણાવો', body: 'તમારી ભાષામાં લખો. શ્રેણી અને વિભાગ અમે આપોઆપ ભરી દઈશું.' },
      { title: 'સ્થળ અને ફોટો ઉમેરો', body: 'તમારું લોકેશન અને સમસ્યાનો સાચો ફોટો આપો, જેથી અધિકારી તેને ઝડપથી શોધી શકે.' },
      { title: 'અહીં જ ટ્રૅક કરો', body: 'કોણ કામ કરે છે અને ક્યાં સુધીમાં ઠીક થશે તે જુઓ. ઠીક ન થાય તો અમને જણાવો.' },
    ],
    notifTitle: 'સૂચનાઓ',
    notifLead: 'તમારી ફરિયાદોના અપડેટ અને અધિકારીઓના સંદેશ.',
    needsAttention: 'તમારા તરફથી જરૂરી',
    updates: 'અપડેટ',
    notifEmptyTitle: 'બધું અપ ટુ ડેટ છે',
    notifEmptyBody: 'અધિકારી ફરિયાદ અપડેટ કરે અથવા તમારી પાસેથી કંઈ જોઈતું હોય ત્યારે તે અહીં દેખાશે.',
    notifEmptyCta: 'સમસ્યા નોંધાવો',
    confirmPrompt: 'શું આ ઠીક થયું? પુષ્ટિ કરો અથવા વાંધો નોંધાવો.',
    profileTitle: 'તમારી પ્રોફાઇલ',
    profileLead: 'તમારી વિગતો અને ફરિયાદોનો સારાંશ.',
    nameLabel: 'નામ',
    emailLabel: 'ઇમેઇલ',
    statFiled: 'નોંધાયેલી ફરિયાદો',
    statOpen: 'હજી ખુલ્લી',
    statFixed: 'ઠીક થયેલી',
    privacyNote: 'સુરક્ષા કે સતામણી જેવા સંવેદનશીલ કેસમાં તમારી ઓળખ છુપાવવામાં આવે છે.',
    openCase: 'ખોલો',
  },
  ur: {
    howTitle: 'شکایت کیسے درج ہوتی ہے',
    howSteps: [
      { title: 'مسئلہ بتائیں', body: 'اپنی زبان میں لکھیں۔ زمرہ اور محکمہ ہم خود بھر دیں گے۔' },
      { title: 'جگہ اور تصویر شامل کریں', body: 'اپنی لوکیشن اور مسئلے کی اصل تصویر دیں تاکہ افسر اسے جلد تلاش کر سکے۔' },
      { title: 'یہیں ٹریک کریں', body: 'دیکھیں کون کام کر رہا ہے اور کب تک ٹھیک ہوگا۔ ٹھیک نہ ہو تو ہمیں بتائیں۔' },
    ],
    notifTitle: 'اطلاعات',
    notifLead: 'آپ کی شکایات کی تازہ کاری اور افسران کے پیغامات۔',
    needsAttention: 'آپ کی طرف سے ضروری',
    updates: 'تازہ کاری',
    notifEmptyTitle: 'سب کچھ تازہ ہے',
    notifEmptyBody: 'جب کوئی افسر شکایت اپڈیٹ کرے یا آپ سے کچھ درکار ہو تو وہ یہاں نظر آئے گا۔',
    notifEmptyCta: 'مسئلہ درج کریں',
    confirmPrompt: 'کیا یہ ٹھیک ہوا؟ تصدیق کریں یا اعتراض درج کریں۔',
    profileTitle: 'آپ کی پروفائل',
    profileLead: 'آپ کی تفصیلات اور شکایات کا خلاصہ۔',
    nameLabel: 'نام',
    emailLabel: 'ای میل',
    statFiled: 'درج شکایات',
    statOpen: 'ابھی کھلی',
    statFixed: 'ٹھیک ہوئی',
    privacyNote: 'تحفظ یا ہراسانی جیسے حساس معاملات میں آپ کی شناخت چھپی رہتی ہے۔',
    openCase: 'کھولیں',
  },
}
