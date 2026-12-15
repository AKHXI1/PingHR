export const APPS_SCRIPT_SNIPPET = `function doPost(e) {
  var data = JSON.parse(e.postData.contents);
  if (data.action === 'ping') {
    return ContentService.createTextOutput(JSON.stringify({ ok: true, email: Session.getActiveUser().getEmail() }))
      .setMimeType(ContentService.MimeType.JSON);
  }
  if (data.action === 'list_sent') {
    var days = Math.max(7, Math.min(365, Number(data.days || 180)));
    var threads = GmailApp.search('in:sent newer_than:' + days + 'd', 0, 200);
    var out = [];
    for (var i = 0; i < threads.length; i++) {
      var msgs = threads[i].getMessages();
      for (var j = 0; j < msgs.length; j++) {
        var m = msgs[j];
        if (!m.isDraft() && (m.getFrom() || '').indexOf(Session.getActiveUser().getEmail()) !== -1) {
          out.push({
            to: m.getTo() || '',
            cc: m.getCc() || '',
            subject: m.getSubject() || '',
            date: m.getDate().toISOString(),
            body_snippet: (m.getPlainBody() || '').slice(0, 1600)
          });
        }
      }
    }
    return ContentService.createTextOutput(JSON.stringify({ ok: true, email: Session.getActiveUser().getEmail(), messages: out }))
      .setMimeType(ContentService.MimeType.JSON);
  }
  var opts = { name: data.sender_name || 'Applicant' };
  if (Array.isArray(data.attachments) && data.attachments.length) {
    opts.attachments = data.attachments.map(function(att) {
      return Utilities.newBlob(Utilities.base64Decode(att.content_b64), att.mime || 'application/pdf', att.name || 'attachment.pdf');
    });
  } else if (data.attachment_b64 && data.attachment_name) {
    var bytes = Utilities.base64Decode(data.attachment_b64);
    opts.attachments = [Utilities.newBlob(bytes, data.attachment_mime || 'application/pdf', data.attachment_name)];
  }
  GmailApp.sendEmail(data.to, data.subject, data.body, opts);
  return ContentService.createTextOutput(JSON.stringify({ ok: true }))
    .setMimeType(ContentService.MimeType.JSON);
}`

export const STARTER_ROLE_PRESETS = [
  {
    id: 'python_backend',
    label: 'Python / FastAPI Backend',
    headline: 'Backend Python & FastAPI Developer',
    titles: ['python developer', 'backend engineer', 'fastapi developer', 'django developer', 'software engineer'],
  },
  {
    id: 'fullstack',
    label: 'Full-Stack Web (React & Node/Python)',
    headline: 'Full-Stack Software Engineer (React / Python)',
    titles: ['full stack developer', 'software engineer', 'react developer', 'web developer', 'frontend developer'],
  },
  {
    id: 'devops_cloud',
    label: 'Cloud / DevOps Engineer',
    headline: 'DevOps & Cloud Infrastructure Engineer',
    titles: ['devops engineer', 'cloud engineer', 'site reliability engineer', 'platform engineer'],
  },
  {
    id: 'data_analyst',
    label: 'Data Analyst / BI',
    headline: 'Data Analyst (SQL & Python)',
    titles: ['data analyst', 'business intelligence analyst', 'analytics engineer', 'data engineer'],
  },
  {
    id: 'java_spring',
    label: 'Java / Spring Boot',
    headline: 'Java & Spring Boot Backend Engineer',
    titles: ['java developer', 'spring boot developer', 'backend engineer', 'software engineer'],
  },
  {
    id: 'ai_ml',
    label: 'AI / ML & Data Engineer',
    headline: 'AI & Machine Learning Engineer',
    titles: ['ai engineer', 'machine learning engineer', 'data scientist', 'python developer', 'llm engineer'],
  },
  {
    id: 'fresher',
    label: 'Fresher / Software Intern',
    headline: 'Junior Software Engineer / Graduate Trainee',
    titles: ['software engineer', 'junior developer', 'graduate engineer trainee', 'software intern', 'python developer'],
  },
]
