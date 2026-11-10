# MedevraView: Feature List

A short guide to what the app does and why. Each feature lists what it is, its purpose and where it is found.

**Roles:** Admin (administrator), CM (care manager), MR (medical representative), MLR (compliance / medical-legal-regulatory reviewer), HCP (healthcare professional), Patient.

All data in this proof of concept is synthetic.

---

## Next Best Action engine

- **Next Best Action recommendations**
  - What: suggests the next best step for a patient or an HCP, such as a reminder, educational material or a visit.
  - Purpose: focus the team's effort where it is most likely to help.
  - Where: CM, MR, Admin.

- **Recommendation queue**
  - What: a prioritised list of open recommendations waiting for review.
  - Purpose: one place to see and work through what needs attention today.
  - Where: CM, MR, Admin.

- **Recommendation review**
  - What: a detail page with the reasons for a recommendation, its eligibility checks and the suggested wording.
  - Purpose: a person always decides before anything is sent.
  - Where: CM, MR, Admin.

- **Safety and compliance checks**
  - What: automatic checks on consent, approved content and contact frequency before an action can go out.
  - Purpose: make sure nothing unapproved, unwanted or too frequent reaches anyone.
  - Where: built into the engine. MLR sees blocked items in summary.

- **Risk and response scoring**
  - What: estimates who is at risk of missing therapy and who is likely to respond.
  - Purpose: rank the options the checks have already allowed.
  - Where: built into the engine. Admin can inspect it.

- **Per-therapy recommendations**
  - What: separate recommendations for patients on more than one therapy.
  - Purpose: each treatment gets the attention it needs.
  - Where: CM.

- **Bulk review**
  - What: approve and send several ready recommendations at once.
  - Purpose: save time on routine items.
  - Where: Admin.

- **Engine operations**
  - What: run engine cycles, adjust engine settings and watch background jobs.
  - Purpose: keep the engine running and tuned.
  - Where: Admin (Engine).

- **Forward projections**
  - What: plays the engine forward on a safe copy of the data to compare "what if" scenarios, such as review capacity, contact limits or routing.
  - Purpose: plan operational changes before making them.
  - Where: Admin (Engine > Projections).

- **Under the hood**
  - What: a view of the models and how they perform.
  - Purpose: transparency about how the engine makes its estimates.
  - Where: Admin, MLR.

- **Why this recommendation**
  - What: each recommendation shows its reasons in plain words, what most influenced the estimate, and which safeguards it passed.
  - Purpose: reviewers can trust and explain every suggestion.
  - Where: CM, MR, Admin.

- **Scheduled timing**
  - What: each action carries a suggested time, and nothing is sent before it.
  - Purpose: reach people at the right moment.
  - Where: CM, MR.

- **Automatic daily cycle**
  - What: the engine can run once a day on its own at a chosen hour.
  - Purpose: fresh recommendations every morning without manual steps.
  - Where: Admin.

- **Simulation charts**
  - What: cycle-by-cycle charts of how recommendations moved through the funnel and how the population changed.
  - Purpose: see the engine working over time.
  - Where: Admin.

## Patient care

- **Patient list and Patient 360**
  - What: the patients assigned to a care manager, each with a full profile: therapies, adherence, history and recommendations.
  - Purpose: the whole picture of a patient in one place.
  - Where: CM. Admin sees everyone.

- **Care management**
  - What: record and confirm conditions and medications, log refills, add instructions and create clinic patients.
  - Purpose: keep each patient's care record accurate.
  - Where: CM.

- **Care requests**
  - What: a work queue of patient requests and follow-ups.
  - Purpose: make sure no patient request is missed.
  - Where: CM.

- **HCP routing**
  - What: suggests suitable doctors for a patient's condition, by specialty and location, including remote care.
  - Purpose: connect patients with the right specialist.
  - Where: CM.

- **Consultations**
  - What: care managers send a patient case to a doctor, and the doctor answers.
  - Purpose: bring clinical expertise into the patient's care.
  - Where: CM sends, HCP answers.

- **Quality measures**
  - What: adherence and care-quality figures for a care manager's panel.
  - Purpose: track how well patients are being supported.
  - Where: CM. Admin sees them under Outcomes.

- **Patient invitations**
  - What: invite a clinic patient to join the patient portal.
  - Purpose: bring patients into their own care.
  - Where: CM.

- **New connection notices**
  - What: care managers are told when a patient on their list connects with a doctor, until they open that patient.
  - Purpose: the care team always knows who else is involved.
  - Where: CM.

- **Care team view**
  - What: the patient's care team, including how each doctor joined it.
  - Purpose: everyone knows who is involved in the patient's care.
  - Where: CM. Patients see their own care team.

- **Corrections**
  - What: recorded medications and conditions can be corrected or withdrawn, with the history kept.
  - Purpose: accurate records without losing what was there before.
  - Where: CM, Patient.

- **Latest activity first**
  - What: patient lists are ordered by the most recent activity.
  - Purpose: the patients who need attention now are at the top.
  - Where: CM, Admin.

## Patient portal

- **My health**
  - What: the patient's conditions, medications and refills; they can report new ones.
  - Purpose: let patients see and help maintain their own record.
  - Where: Patient.

- **Health plan**
  - What: daily check-ins, health readings, goals and motivation rewards, with reminders.
  - Purpose: support healthy habits and medication adherence between visits.
  - Where: Patient. The care team sees the outcome.

- **Health report**
  - What: download a summary of one's own health record as a PDF.
  - Purpose: share it with any doctor.
  - Where: Patient.

- **My doctors**
  - What: find and connect with one's own doctors, and choose what to share with each: medication progress and, separately, health readings.
  - Purpose: patient-controlled sharing with their doctors.
  - Where: Patient. HCP answers connection requests.

- **Messages**
  - What: the patient's inbox for reminders and approved educational material.
  - Purpose: one place for everything the care team sends.
  - Where: Patient.

- **Consent and preferences**
  - What: choose which channels and kinds of contact are allowed.
  - Purpose: patients stay in control of how they are contacted.
  - Where: Patient.

- **Check-ins, streaks and badges**
  - What: a daily check-in calendar, a streak count, coins for completed check-ins and badges at milestones.
  - Purpose: keep patients motivated between visits.
  - Where: Patient.

- **Opt-in leaderboard**
  - What: patients may join a leaderboard that shows chosen aliases only.
  - Purpose: friendly motivation without exposing anyone.
  - Where: Patient.

- **Units of measure**
  - What: readings can be entered in common units and are converted automatically.
  - Purpose: fewer entry mistakes, consistent figures.
  - Where: Patient. Admin manages the list.

- **Check-in reminders**
  - What: a gentle reminder after a missed check-in, at a sensible local time.
  - Purpose: help patients stay on track.
  - Where: Patient.

## HCP engagement (commercial)

- **HCP list and HCP 360**
  - What: the HCPs assigned to a representative, each with a profile: specialty, engagement history and recommendations.
  - Purpose: prepare for meaningful, relevant conversations.
  - Where: MR. Admin sees everyone.

- **My HCP work**
  - What: the representative's own proposals, meetings and follow-ups.
  - Purpose: organise day-to-day field work.
  - Where: MR.

- **Meetings**
  - What: representatives propose meetings; HCPs accept or decline and can add them to their calendar.
  - Purpose: simple, respectful meeting scheduling.
  - Where: MR proposes, HCP responds.

- **Territories**
  - What: territories, and permission for a representative to engage an HCP outside their own territory.
  - Purpose: clear ownership of HCP relationships.
  - Where: Admin.

- **HCP contact preferences**
  - What: HCPs choose which channels they accept and can opt out of promotional contact.
  - Purpose: respect each HCP's wishes.
  - Where: HCP sets them. MR and Admin can record what an HCP asked for.

- **CRM hand-off**
  - What: export approved actions and their outcomes for a CRM or automation system.
  - Purpose: fit into existing tools.
  - Where: MR, CM, Admin.

- **HCP intent signals**
  - What: an HCP can tell their representative they are interested, would like a meeting, need more information, or not now.
  - Purpose: representatives follow up on what the HCP actually asked for.
  - Where: HCP sends; MR acts on it.

- **Follow-up tasks**
  - What: follow-ups and HCP requests become tasks with due dates for the representative.
  - Purpose: nothing an HCP asks for is forgotten.
  - Where: MR.

- **Calendar files**
  - What: a booked meeting can be saved straight into the HCP's calendar.
  - Purpose: fewer missed meetings.
  - Where: HCP.

- **Cross-territory requests**
  - What: a representative can ask to engage an HCP outside their territory; an administrator approves.
  - Purpose: flexible coverage with clear ownership.
  - Where: MR asks, Admin approves.

- **Panel insights**
  - What: group figures on how an HCP's patients are doing with their medicines, only for patients who agreed to anonymous statistics and only for large enough groups.
  - Purpose: more relevant, evidence-based conversations.
  - Where: MR, Admin.

- **Best channel and timing**
  - What: each HCP's preferred channel and contact window, learned from past responses.
  - Purpose: contact HCPs the way they prefer.
  - Where: MR.

- **Approved pitch and product files**
  - What: the approved product material and files a representative may use.
  - Purpose: consistent, compliant conversations.
  - Where: MR. MLR approves.

## HCP portal

- **Inbox and representative channel**
  - What: messages from the care team, kept separate from content sent by representatives.
  - Purpose: clinical and commercial communication stay apart.
  - Where: HCP.

- **My patients**
  - What: patients who chose to share with this doctor, plus consultation requests. Connection requests show the patient's name and year of birth.
  - Purpose: support the patients they treat.
  - Where: HCP.

- **Shared health readings**
  - What: a view-only list of a patient's recent health readings, only while that patient chooses to share them with this doctor.
  - Purpose: better-informed care, with the patient in control.
  - Where: HCP.

- **Patient referral**
  - What: invite a patient you treat to join the app, with an email written for that purpose.
  - Purpose: grow patient participation through their own doctor.
  - Where: HCP.

- **Profile and specialties**
  - What: the HCP's own profile; they can ask for their specialties to be changed.
  - Purpose: accurate information for routing and engagement.
  - Where: HCP requests, Admin approves.

- **Pause patient requests**
  - What: a doctor can pause new connection requests from patients while keeping existing ones.
  - Purpose: manage their own workload.
  - Where: HCP.

- **Practice location**
  - What: doctors record where they practise and which countries they serve remotely; an administrator can confirm it.
  - Purpose: accurate routing across countries.
  - Where: HCP, Admin.

## Content and governance (MLR)

- **Content library**
  - What: all patient and HCP material with its approval status and versions.
  - Purpose: only approved material is ever used.
  - Where: MLR and Admin see everything. CM and MR see approved items.

- **Content proposals**
  - What: suggest new or revised material for review.
  - Purpose: field and care teams can contribute content.
  - Where: MR (HCP material), CM (patient education).

- **MLR review**
  - What: separate medical, legal and regulatory sign-off of content, with expiry and versioning.
  - Purpose: meet compliance requirements before content is used.
  - Where: MLR only. Admin cannot approve.

- **Care clearance**
  - What: the hospital's own clearance of care material for a place, separate from MLR.
  - Purpose: local clinical governance.
  - Where: Admin.

- **Products**
  - What: the product catalogue and where each product is approved.
  - Purpose: promote only what is approved in each market.
  - Where: MLR.

- **Audit log**
  - What: a record of every important action, with personal details masked where needed.
  - Purpose: accountability and traceability.
  - Where: MLR, Admin.

- **Version history and four-eyes approval**
  - What: every content version is kept; approval can require a second reviewer; minor and material changes are told apart.
  - Purpose: clear audit trail and safer approvals.
  - Where: MLR.

- **Review context and claim evidence**
  - What: each submission states its purpose, audience and the evidence behind each claim.
  - Purpose: faster, better-informed reviews.
  - Where: MR, CM submit; MLR reviews.

- **Questions to MLR**
  - What: HCPs and authors can ask questions about material, and reviewers reply in a thread.
  - Purpose: clarify content without leaving the app.
  - Where: HCP, MR, CM, MLR.

- **Approval expiry**
  - What: each approval can have its own validity period; expired material is no longer used.
  - Purpose: content stays current.
  - Where: MLR.

## Analytics

- **Dashboard**
  - What: headline figures on adherence, engagement, open work and safeguards.
  - Purpose: a quick view of how the programme is doing.
  - Where: Admin, MLR.

- **Outcomes and learning**
  - What: how recommendations performed, compared with earlier outreach.
  - Purpose: show impact and guide improvement.
  - Where: Admin, MLR.

- **Long-term trend**
  - What: key measures and response rates kept over time, up to two years.
  - Purpose: see lasting change, not just recent months.
  - Where: Admin, MLR.

- **Commercial measures**
  - What: meeting and request conversion, engagement funnel, and an estimate of representatives' time saved.
  - Purpose: show the commercial value of the engine.
  - Where: Admin.

- **Holdout testing**
  - What: a randomised share of synthetic patients is held back, so engine results can be compared fairly.
  - Purpose: honest evidence of impact.
  - Where: Admin, MLR.

- **Like-for-like comparison**
  - What: engine outreach compared with earlier outreach on comparable people.
  - Purpose: a fair picture of what the engine adds.
  - Where: Admin, MLR.

- **Models and estimates**
  - What: each model's versions and how its estimates compared with what happened.
  - Purpose: confidence that the models stay accurate.
  - Where: Admin, MLR.

- **Dashboard shortcuts**
  - What: dashboard figures link straight to the matching filtered list.
  - Purpose: go from a number to the work in one click.
  - Where: Admin, MLR.

## AI assistance (Medevra Insights)

- **Case brief**
  - What: an AI-written summary of a patient's situation for the care manager.
  - Purpose: faster preparation for a patient conversation.
  - Where: CM.

- **Recommendation explanations**
  - What: plain-language wording of why a recommendation was chosen.
  - Purpose: easier review decisions.
  - Where: CM, MR.

- **Engagement brief**
  - What: a short brief before engaging an HCP.
  - Purpose: better-prepared HCP conversations.
  - Where: MR.

- **Queue and cycle-time summaries**
  - What: summaries of the care-request queue and how fast requests are handled.
  - Purpose: help care managers plan their work.
  - Where: CM.

- **Compliance summary**
  - What: a summary of overall audit activity.
  - Purpose: a faster compliance overview.
  - Where: MLR.

- **AI diagnostics**
  - What: checks of what data the AI may and may not see, and its safety checks.
  - Purpose: confidence that the AI stays within its limits.
  - Where: Admin.

The AI only words what the rules have already decided. It never makes eligibility or approval decisions.

- **Grounded AI wording**
  - What: AI text is checked claim by claim against the facts it was given, and is clearly labelled as AI.
  - Purpose: trustworthy, transparent AI help.
  - Where: CM, MR, MLR.

- **Works with a local AI model**
  - What: AI features can run on a model hosted on the organisation's own machine, or fall back to fixed templates.
  - Purpose: use AI without sending data to outside services.
  - Where: Admin sets up.

## Administration

- **Users and assignments**
  - What: manage accounts and assign patients and HCPs to staff.
  - Purpose: everyone sees only what they are responsible for.
  - Where: Admin.

- **Invitations**
  - What: invite staff and professionals by role.
  - Purpose: controlled onboarding.
  - Where: Admin, and HCP for some roles. All invitations are visible to Admin.

- **Catalogues**
  - What: the specialties list and the health-plan measurements.
  - Purpose: keep reference lists consistent.
  - Where: Admin.

- **Institution settings**
  - What: which areas of the app are on (care, commercial) and how data may flow between them.
  - Purpose: fit the app to each organisation.
  - Where: Admin.

- **Data unification**
  - What: match records about the same HCP or patient from different sources; uncertain matches wait for a person to accept or reject them.
  - Purpose: one trusted profile per person, with no guesswork.
  - Where: Admin.

- **Mail check**
  - What: a quick check that the email connection works, reporting only whether it succeeded.
  - Purpose: fix email problems without exposing settings.
  - Where: Admin (operator tool).

- **Bulk invitations and personal notes**
  - What: invite several people at once, with an optional personal note.
  - Purpose: faster onboarding.
  - Where: Admin, HCP.

- **Requests inbox**
  - What: one place for specialty changes, privacy requests and other requests waiting for a decision.
  - Purpose: nothing waits unnoticed.
  - Where: Admin.

- **Engine settings**
  - What: contact limits, risk weights, priorities and other engine settings, validated before they apply.
  - Purpose: tune the engine to the organisation.
  - Where: Admin.

- **Demo data reset**
  - What: rebuild the demonstration data while keeping accounts, content governance and history.
  - Purpose: a clean demo at any time.
  - Where: Admin (local demo only).

- **Background jobs**
  - What: long tasks such as engine cycles and projections run in the background with visible progress.
  - Purpose: the app stays responsive.
  - Where: Admin.

## Accounts, privacy and security

- **Sign-up and sign-in**
  - What: patient self sign-up, email verification and password recovery.
  - Purpose: secure, simple access.
  - Where: all roles. Only patients can sign up on their own.

- **Role-based access**
  - What: each role sees only the records and actions it is allowed.
  - Purpose: privacy and separation of duties.
  - Where: all roles.

- **Data and privacy**
  - What: view legal documents, manage consents, export one's own data and make privacy requests.
  - Purpose: privacy rights for every user.
  - Where: all roles. Admin handles requests.

- **Legal document history**
  - What: every published version of each legal document, each readable as it was published.
  - Purpose: transparency about what was agreed and when.
  - Where: all roles, and visitors.

- **My account**
  - What: a staff member's own verification status and who invited them.
  - Purpose: trust in who is who on the platform.
  - Where: CM, MR, MLR, Admin. HCPs see this on their profile.

- **Account deletion**
  - What: a patient's account and data can be permanently removed on request.
  - Purpose: the right to be forgotten.
  - Where: Patient requests, Admin carries it out.

## Security and trust

Built in across the platform.

- **Rate limiting**
  - What: repeated requests in a short time are slowed down or refused.
  - Purpose: protect accounts and keep the service available.

- **Anti-abuse limits**
  - What: limits on how often certain actions can be repeated, such as connection requests and invitations.
  - Purpose: prevent spam and misuse.

- **Personal data masking**
  - What: personal details are hidden from anyone who is not responsible for that person.
  - Purpose: people see only what their work needs.

- **Least-privilege access**
  - What: every action is checked on the server against the person's permissions and assignments.
  - Purpose: no one can reach data or actions outside their role.

- **Separation of duties**
  - What: the people who create content, approve it and run the system are kept apart.
  - Purpose: no single role can push material through alone.

- **Protected audit history**
  - What: the audit trail is protected against changes and deletion, and is kept across data resets.
  - Purpose: a reliable record of who did what, and when.

- **Secure sign-in**
  - What: passwords are stored securely, sign-in is confirmed with one-time email codes, and sessions expire.
  - Purpose: keep accounts safe.

- **Session control**
  - What: changing a password signs the account out everywhere.
  - Purpose: a compromised session cannot linger.

- **No account guessing**
  - What: the app answers the same way whether or not an email belongs to an account.
  - Purpose: nobody can find out who uses the platform.

- **Request forgery protection**
  - What: every change made from the browser is checked to come from the app itself.
  - Purpose: block malicious websites from acting on a user's behalf.

- **Browser security settings**
  - What: strict browser security headers and content rules on every page.
  - Purpose: reduce the risk of injected content.

- **Input checks**
  - What: every request is validated before it is used.
  - Purpose: prevent malformed or harmful data.

- **Safe file uploads**
  - What: uploaded files are checked for type before they are stored.
  - Purpose: keep the content library clean.

- **Safe retries**
  - What: a request sent twice by accident is applied once.
  - Purpose: no duplicate actions from flaky connections.

- **Safe simultaneous decisions**
  - What: two reviewers acting at the same moment cannot both decide the same item.
  - Purpose: consistent, single decisions.

- **Emergency administrator recovery**
  - What: an audited, operator-only procedure to recover administrator access.
  - Purpose: regain control safely if access is lost.

- **Privacy-safe logs**
  - What: system logs avoid personal details and secrets.
  - Purpose: operations can be monitored without exposing data.

- **Isolated projections**
  - What: forward projections run on a separate copy and cannot send messages or change live data.
  - Purpose: experiment safely.

- **Data stays local**
  - What: no application data is sent to outside AI services.
  - Purpose: keep health data in the organisation's control.

- **Verified backups**
  - What: backups are taken before resets and database upgrades, and checked by restoring them.
  - Purpose: changes can always be undone.

- **No secrets in code**
  - What: passwords and keys live in the server's configuration, never in the code.
  - Purpose: safer sharing and deployment.

- **Synthetic data**
  - What: all demonstration data is generated; no real patient or HCP data is used.
  - Purpose: demonstrate freely without privacy risk.

## Everyday experience

- **Work counts in the menu**
  - What: the menu shows how many items are waiting in each area.
  - Purpose: see at a glance where attention is needed.
  - Where: all roles.

- **Light and dark themes**
  - What: every screen works in light and dark mode.
  - Purpose: comfortable use in any setting.
  - Where: all roles.

- **Phone, tablet and desktop**
  - What: layouts adapt to any screen size.
  - Purpose: work from anywhere.
  - Where: all roles.

- **Accessibility**
  - What: keyboard navigation, screen-reader labels and checked colour contrast.
  - Purpose: usable by everyone.
  - Where: all roles.

- **Clear error and offline messages**
  - What: friendly pages for missing pages, busy moments and lost connections, with a way to try again.
  - Purpose: people always know what happened and what to do.
  - Where: all roles.

- **Terms updates**
  - What: when terms change in a way that matters, people are asked to accept the new version.
  - Purpose: everyone works under current terms.
  - Where: all roles.

- **Multiple countries and time zones**
  - What: people and places in several countries, with dates shown for the right local day.
  - Purpose: ready for international programmes.
  - Where: all roles.

- **Email notifications**
  - What: invitations, sign-in codes, reminders and decisions arrive by email when configured.
  - Purpose: people are told what needs them.
  - Where: all roles.

- **Mobile-ready API**
  - What: a versioned API that native mobile apps can use.
  - Purpose: a path to mobile apps.
  - Where: Developers.

- **Built-in demo data**
  - What: a complete, realistic synthetic population of patients, HCPs and history.
  - Purpose: demonstrate everything without real data.
  - Where: Admin.

