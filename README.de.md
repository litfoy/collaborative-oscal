# Collaborative OSCAL

**Unser Ziel sind gemeinsame Compliance-Daten, unabhängige Prüfungen und nachvollziehbare Entscheidungen.**

[English](README.md) · [Lokale Demo](#lokale-demo) · [Architektur](docs/architecture/overview.md) · [Mitwirken](CONTRIBUTING.md)

Collaborative OSCAL ist eine selbst hostbare Open-Source-Anwendung für Governance, Risikomanagement und Compliance. Teams dokumentieren einmal, wie ein System eine Schutzmaßnahme umsetzt. Jeder Fachbereich prüft sie anschließend anhand seiner eigenen Anforderungen. Die Arbeit erfolgt im Browser und setzt weder Git- noch JSON-Kenntnisse voraus. [NIST OSCAL](https://pages.nist.gov/OSCAL/) ist das native Datenmodell.

> **Alpha · Nur fiktive Daten verwenden.** Ein unabhängiges Sicherheitsaudit steht aus. Die Anwendung eignet sich weder für den Produktivbetrieb noch für vertrauliche Daten oder verbindliche Compliance-Entscheidungen. Getrennte Prüfergebnisse lassen sich bereits dokumentieren. Die persönliche Unabhängigkeit der Prüfenden kann die Anwendung noch nicht nachweisen.

## Eine Schutzmaßnahme, drei Prüffragen

Ein System nutzt Multifaktor-Authentifizierung (MFA). Drei Fachbereiche können vom selben veröffentlichten Systemsicherheitsplan (SSP) ausgehen und zu unterschiedlichen Ergebnissen kommen.

![Drei Teams prüfen unabhängig voneinander dieselbe dokumentierte Umsetzung der Mehrfaktor-Authentifizierung.](./assets/collaborative-oscal-vision.svg)

- **Informationssicherheit** — Ist MFA für alle Administrationskonten verpflichtend?
- **Datenschutz** — Lassen sich personenbezogene Daten ohne zweiten Faktor exportieren?
- **KI-Governance** — Müssen sich Prüfende vor einer Modellfreigabe erneut authentifizieren?

Jeder Fachbereich legt den Prüfumfang im eigenen Prüfplan (Assessment Plan, AP) fest und dokumentiert seine Feststellungen in den Prüfergebnissen (Assessment Results, AR). Die Anmeldung am Administrationskonto kann den Test bestehen, obwohl sich MFA bei der Modellfreigabe umgehen lässt. Eine Feststellung gilt für das jeweils geprüfte Ziel.

## Lokale Demo

Den folgenden Befehl im Stammverzeichnis des Repositorys mit Docker Compose ab Version 2 ausführen. Beim Start laufen die Datenbankmigrationen und die Anwendung lädt fiktive Demodaten. Vor einem Update eine vorhandene Demodatenbank sichern.

```bash
docker compose up --build -d
```

[http://localhost:3000](http://localhost:3000) öffnen. Die lokale Demo verwendet eine gemeinsame Identität und benötigt keinen externen Identitätsanbieter. **Die Demo nur lokal betreiben.** Wer darauf zugreifen kann, hat dieselben Rechte.

### Die KI-Governance-Demo erkunden

1. Im Arbeitsbereich Acme das System **Agentic AI Development Platform** öffnen. Den veröffentlichten SSP und die Komponenten der fiktiven Entwicklungsplattform ansehen.
2. Im Prüfplan das Prüfziel zur Nachvollziehbarkeit der Modellversionen suchen.
3. Die Beobachtung zu `MG-2.2-006` lesen. Nur zwei von drei untersuchten Freigaben ließen sich einer konkreten genehmigten Modellversion im Register zuordnen. Die Feststellung `not-satisfied` gilt allein für dieses Prüfziel.

Die Demo enthält NIST SP 800-53, einen Katalog auf Basis des [NIST AI RMF Generative AI Profile](https://www.nist.gov/publications/artificial-intelligence-risk-management-framework-generative-artificial-intelligence) und Inhalte zum EU AI Act. Beispielhafte Zuordnungen zeigen Beziehungen zwischen Anforderungen. Sie belegen weder rechtliche Gleichwertigkeit noch regulatorische Konformität. Die Nachweislinks sind fiktiv.

Neue Demos importieren die unveränderten OSCAL-Kataloge zu [NIST GenAI](examples/catalogs/nist-ai-rmf-gen-ai-1.0.0-catalog.provenance.json) und zum [EU AI Act](examples/catalogs/eu_ai_act_catalog.provenance.json). Vollständig eingerichtete Demos behalten ihre bisherigen Revisionen. Die Zusammenfassungen im EU-Katalog sind keine verbindlichen Rechtstexte.

[Demo und Fehlerbehebung](docs/architecture/ai-governance-demo-seed.md) · [Entwicklerleitfaden](docs/development.md)

## Aktueller Funktionsumfang

| Bereich | Implementierter Funktionsumfang oder Status |
| --- | --- |
| Anforderungskataloge | Import, hierarchische Darstellung und unveränderliche Quellrevisionen. |
| Anforderungsprofile | Explizite Control-Auswahl aus mehreren gepinnten Katalogrevisionen. Vollständige OSCAL Profile Resolution ist zurückgestellt. |
| Anforderungszuordnungen | Explizite katalogübergreifende Beziehungen ohne automatische Gleichwertigkeits- oder Compliance-Ableitung. |
| Komponentendefinitionen | Wiederverwendbare Schutzmaßnahmen als OSCAL Component Definitions. |
| Systeme und Umsetzungsregister | Informationssysteme, konkrete Systemkomponenten und anforderungsspezifische Implementierungen. |
| Compliance Explorer | Schreibgeschützte Requirements- und Measures-Ansichten für ein ausgewähltes System und ein bis fünf Profile. Identische Quell-Controls werden zusammengeführt, ihre Profilzugehörigkeiten bleiben sichtbar. Nur explizit mit dem System verknüpfte Implementierungen werden angezeigt. |
| Systemsicherheitspläne (SSP) | Katalogbasierte Pläne, Validierung, explizite Zuordnungen von Umsetzungen und unveränderliche veröffentlichte Dokumentversionen. |
| Prüfpläne (AP) | Prüfumfang, Prüfziele, Prüfgegenstände, Aktivitäten, Aufgaben, Rollen und Referenzen auf historische SSP-Versionen. |
| Prüfergebnisse (AR) | Menschlich erstellte oder importierte geprüfte Controls, Beobachtungen, Nachweisreferenzen und Feststellungen mit Verweisen auf historische AP-Versionen. |
| Assessment-Automatisierung | Authentifizierter, mandantenbezogener REST-Import unterstützter nativer OSCAL-1.2.1-Assessment-Results-JSON-Dokumente in den bestehenden Arbeits- und Veröffentlichungslebenszyklus. |
| Veröffentlichung und Historie | Änderbare Arbeitsstände mit unveränderlichen publizierten SSP-/AP-/AR-Snapshots und gepinnten historischen Referenzen. |
| Optimistische Nebenläufigkeit | Der Schutz auf Aggregatebene ist für APs, ARs, SSPs, Profile, Mapping Collections, Component Definitions, Information Systems, einzelne System Components und Control Implementations (einschließlich Responsibilities) implementiert. Für APs, ARs und SSPs hat der Maintainer den Schutz mit KI-Unterstützung geprüft und verifiziert; dies war kein externes Audit. Für Profile und Mapping Collections steht die Prüfung noch aus. |
| Supply-Chain-Transparenz | CycloneDX-Abhängigkeits-SBOMs für Python/API und npm/Web, jeweils Laufzeit- und Entwicklungsabhängigkeiten. Erzeugung in der CI konfiguriert. |
| Gemeinsame Nachweisverwaltung | Verwaltete, versionierte Dateiablage mit prüfungsübergreifender Wiederverwendung: **nicht implementiert**. |
| Risiko- und POA&M-Management | Eigenständige Prozesse zur Risikobehandlung und Maßnahmenverfolgung: **nicht implementiert**. |

Der native REST-Import von OSCAL Assessment Results nutzt dieselbe Arbeitsstandsvalidierung, den gepinnten AP-Kontext und den Veröffentlichungslebenszyklus wie manuell erstellte Prüfergebnisse. Nachweise werden derzeit als OSCAL-Referenzen abgebildet, nicht als verwaltete Dateien. Siehe [REST-Import von Prüfergebnissen](docs/assessment-result-import.md).

Die Oberfläche unterstützt Deutsch und Englisch. Die Sprachwahl lässt importierte und selbst verfasste Inhalte unverändert.

### Ein System erkunden

Im schreibgeschützten Compliance Explorer ein System und **ein bis fünf Profile** auswählen. Die Standarddemo legt diese Profile nicht an. Bei Bedarf vorher ein Profil erstellen. Die Auswahl erzeugt keine dauerhafte Zuordnung und sagt nichts über die Anwendbarkeit aus.

**Requirements** zeigt identische Quellanforderungen einmal an und behält die Profilzugehörigkeiten bei. **Measures** gruppiert nur die aktuelle Seite. Fehlt eine Umsetzung, ist für dieses System keine verknüpfte Umsetzung dokumentiert. Der Explorer leitet daraus keinen Verstoß ab, zeigt keine Prüfurteile und berechnet keinen Compliance-Score.

### Berechtigungen und Beteiligungshistorie

[ADR 0029](docs/adr/0029-alpha-authorization-types-provenance.md) beschreibt, wie die Anwendung künftig feststellen soll, wer am Prüfgegenstand mitgewirkt hat und wer ihn unabhängig beurteilen darf.

- **Technische Grundlagen** sind [getrennte Datenbankrollen](docs/architecture/database-roles.md), [Transaktionsgrenzen](docs/architecture/command-transactions.md) und [mandantenbezogene Referenzen](docs/architecture/relational-integrity.md). Umsetzungen entstehen zunächst ohne Systembindung. Die erste Bindung bleibt bestehen, auch wenn die Umsetzung aus einem SSP entfernt wird.
- **Operative Zuständigkeiten** erhalten [dauerhafte Kennungen](docs/architecture/responsibility-assignments.md). Entfernte Zuordnungen bleiben nachvollziehbar. Persönliche Zuweisungen warten zunächst auf Bestätigung, auch bei Selbstzuweisung. Sie bleiben anwendungsintern und werden nicht in OSCAL-Dokumente exportiert.
- **Beteiligungshistorie** ist bisher im [Datenbankschema des Journals](docs/architecture/participation-journal.md) vorbereitet (29.1c4a). Die Anwendung erfasst noch keine Beteiligungsereignisse. Bei Systemen aus der Zeit vor der Aktivierung bleibt eine Lücke in der Historie. **Eine fehlende Historie belegt keine Unabhängigkeit.**

Im nächsten Schritt (29.1c4b) sollen Ereignisse und ihre Reihenfolge in derselben Transaktion gespeichert werden. Das muss auch bei parallelen Änderungen der SSP-Zuordnungen und bei Rollbacks funktionieren. Spätere Pakete behandeln die verpflichtende Erfassung, Berechtigungen je Ressource, die Bestätigung von Zuständigkeiten, Prüfungsarten, persönliche Funktionstrennung und eine Mehrbenutzerdemo.

## Architektur

Collaborative OSCAL ist ein modularer Monolith. Das Frontend mit Next.js, React und TypeScript nutzt ein Backend for Frontend (BFF). Die Python-API verwendet FastAPI, SQLAlchemy und PostgreSQL. [OpenID Connect und Mandantenzugehörigkeit](docs/architecture/identity-and-access.md) bilden außerhalb der lokalen Demo die Grundlage der Zugriffskontrolle.

Ein veröffentlichter Prüfplan verweist auf eine konkrete veröffentlichte SSP-Version. Die veröffentlichten Prüfergebnisse verweisen auf eine konkrete Prüfplanversion. Änderungen am Arbeitsstand lassen diese Historie unberührt. Neue Dokumente verwenden in der Regel OSCAL 1.2.1. Importierte und historische Dokumente behalten ihre deklarierte Version.

### Zusammenspiel mit OSCAL Compass

Python ermöglicht die Wiederverwendung von [Compliance Trestle](https://github.com/oscal-compass/compliance-trestle) über einen [Adapter](docs/adr/0002-oscal-adapter-boundary.md). Die Validierung kombiniert Trestle-Modelle, einschlägige JSON-Schemas des NIST und anwendungsspezifische Integritätsprüfungen. Die semantische Prüfung ist noch unvollständig.

Der Browser-Workflow ergänzt Werkzeuge von [OSCAL Compass](https://oscal-compass.dev/) wie [Agile Authoring](https://github.com/oscal-compass/compliance-trestle-agile-authoring) für GitOps. PostgreSQL ist die führende Datenquelle im Betrieb. Unterstützte OSCAL-Dokumente lassen sich als JSON austauschen. [Compliance to Policy](https://github.com/oscal-compass/compliance-to-policy) ist bislang nicht integriert.

Siehe [Architekturübersicht](docs/architecture/overview.md), [Domänenmodell](docs/architecture/domain-model.md), [Architecture Decision Records](docs/adr/README.md), [Concurrency-ADR](docs/adr/0022-aggregate-optimistic-concurrency.md), [SSP-ADR](docs/adr/0017-system-security-plans.md), [AP-ADR](docs/adr/0019-assessment-plans.md) und [AR-ADR](docs/adr/0020-assessment-results.md).

Schema-valide OSCAL-Dokumente beweisen weder regulatorische Konformität noch garantieren sie Interoperabilität mit jedem OSCAL-Werkzeug. Siehe [Katalogimport](docs/catalog-import.md), [Entscheidung zur Profilauflösung](docs/adr/0016-defer-profile-resolution.md) und [Interoperabilitätsbefunde zur AI-Governance-Demo](docs/architecture/ai-governance-demo-interoperability-findings-2026-11-17.md).

## Roadmap und Voraussetzungen für die Beta

Nach ADR 0029 stehen ein Systeminventar mit OSCAL Inventory Items, Risikobehandlung und Maßnahmenverfolgung über Plans of Action and Milestones (POA&M) zur Diskussion. Weitere Vorhaben sind wiederverwendbare, versionierte Nachweise, seitenübergreifende Explorer-Ansichten, gemeinsame Stammdaten für Beteiligte und Rollen, Katalogbearbeitung, Profile Resolution und genauere semantische Prüfungen. Umfang und Zeitplan sind offen.

Für eine Beta müssen beide Voraussetzungen erfüllt sein.

1. Eine dokumentierte Konsolidierung und ein Refactoring mit Angaben zu Umfang, Befunden und Entscheidungen.
2. Eine unabhängige Prüfung durch eine andere Person als den Maintainer mit Erfahrung in Python und Softwaresicherheit. Befunde und Antworten werden veröffentlicht.

## Entwicklung und Mitarbeit

Menschen steuern die Entwicklung und setzen dabei **in erheblichem Umfang KI-Werkzeuge** ein. Der Initiator und Maintainer hat Erfahrung in der Backend-Entwicklung mit Java und C, in Softwarearchitektur und Governance sowie weniger praktische Erfahrung mit Python. Er verantwortet Produktausrichtung, Architekturentscheidungen, Abnahmen und Releases. KI unterstützt bei Spezifikation, Implementierung und Reviews. Teile des generierten Codes warten noch auf eine unabhängige manuelle Prüfung.

Besonders willkommen sind Python- und Sicherheitsreviews, reproduzierbare Beispiele für den Austausch von OSCAL-Dokumenten und Rückmeldungen aus der fachübergreifenden Praxis. Bitte fiktive oder bereinigte Beispiele verwenden und für jeden Commit mit `git commit -s` den DCO-Sign-off ergänzen.

Die CI führt bei Pushes und Pull Requests API-Prüfungen und PostgreSQL-Integrationstests mit getrennten Datenbankrollen aus. Der [Entwicklerleitfaden](docs/development.md) beschreibt die Prüfungen für Backend und Frontend. Die [Kompatibilitätsnotizen zu Prüfergebnissen](docs/architecture/assessment-results-compatibility-probes-2026-11-17.md) enthalten Beispiele für den Datenaustausch.

Siehe [CONTRIBUTING.md](CONTRIBUTING.md) für Beitragsrichtlinien, [MAINTAINERS.md](MAINTAINERS.md) für Maintainer-Verantwortlichkeiten und [SECURITY.md](SECURITY.md) für koordinierte Meldungen von Sicherheitslücken. Transparenz über KI-Nutzung und Erwartungen an Contributors sind in [AI_USAGE.md](AI_USAGE.md) dokumentiert.

## Danksagung

Collaborative OSCAL baut auf der Arbeit vieler Open-Source-Projekte und Communities auf:

- [NIST OSCAL](https://pages.nist.gov/OSCAL/) – der zugrunde liegende offene Standard.
- [OSCAL Compass](https://github.com/oscal-compass) – Werkzeuge und Ressourcen für OSCAL-basierte Compliance-Workflows.
- [Compliance Trestle](https://github.com/oscal-compass/compliance-trestle) – Verarbeitung und Validierung von OSCAL-Dokumenten.
- [OSCAL Compass Content](https://github.com/oscal-compass/oscal-content) – wiederverwendbare Inhalte, darunter der NIST AI RMF Generative AI-Katalog der Demo.
- Den Maintainern, Contributors und weiteren Open-Source-Bibliotheken, die das Projekt ermöglichen.
- Dem fachlichen Austausch in der LF AI & Data Security & Compliance Working Group.

Collaborative OSCAL ist unabhängig und weder offiziell mit NIST, OSCAL Compass, CNCF oder der Linux Foundation verbunden noch von diesen Organisationen offiziell unterstützt.

## Lizenz

Die selbst entwickelte Software steht unter der [Apache License 2.0](LICENSE). Hinweise zur Projektzuordnung stehen in [NOTICE](NOTICE).

Für Kataloge, Schemas, Fixtures, Dependencies und Container-Inhalte Dritter gelten weiterhin deren jeweilige Lizenzen und Namensnennungspflichten. Die Softwarelizenz lizenziert solche Inhalte **nicht** um. Siehe:

- [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)
- [docs/license-compliance-assessment.md](docs/license-compliance-assessment.md)
- [docs/npm-license-inventory.json](docs/npm-license-inventory.json)
- [docs/python-license-inventory.runtime.json](docs/python-license-inventory.runtime.json)

Soweit Urheberrechte oder ähnliche Rechte bei den Collaborative-OSCAL-Contributors liegen, wird die projekterstellte Dokumentation unter [Creative Commons Attribution 4.0 International](LICENSES/CC-BY-4.0.txt) (CC BY 4.0) bereitgestellt. Dazu gehören die Root-Dateien `README.md`, `README.de.md`, `CONTRIBUTING.md`, `SECURITY.md`, `MAINTAINERS.md`, `AI_USAGE.md` und `TECHNICAL_DEBT.md`, `assets/README.md` sowie projekterstellte Markdown-Dateien unter `docs/`, einschließlich Architecture Decision Records und Architekturdokumentation. Die Lizenz gilt für selbst verfasste Inhalte, nicht für darin eingebettete Inhalte Dritter.

Projekterstellte grafische Dokumentation und der Lizenzstatus der einzelnen Bilder sind separat in [assets/README.md](assets/README.md) beschrieben. `CODE_OF_CONDUCT.md` basiert auf dem Contributor Covenant, Version 2.1, und unterliegt weiterhin den CC-BY-4.0-Bedingungen dieser Upstream-Version, wie in der Datei dokumentiert; es ist nicht Teil der Lizenzierung projekterstellter Dokumentation.

Ausgenommen sind Softwarequellcode und Skripte (Apache-2.0), Dokumentation Dritter und übernommenes normatives Material, OSCAL-Kataloge und -Schemas, Test-Fixtures, Provenienzmanifeste, generierte Abhängigkeitsinventare und SBOMs, grafische Inhalte Dritter, Lizenztexte und Third-Party-Notices sowie Dateien mit eigenen anwendbaren Lizenzbedingungen. Für diese Materialien gelten weiterhin ihre jeweiligen Bedingungen. Inhalte Dritter werden dadurch nicht um-lizenziert.

## Weiterführende Informationen

- [NIST OSCAL](https://pages.nist.gov/OSCAL/)
- [OSCAL Compass](https://oscal-compass.dev/) · [GitHub](https://github.com/oscal-compass)
- [Compliance-Trestle-Dokumentation](https://oscal-compass.github.io/compliance-trestle/)
- [NIST AI Risk Management Framework](https://www.nist.gov/itl/ai-risk-management-framework)
- [LF AI & Data](https://lfaidata.foundation/)
- [BSI – Stand-der-Technik-Bibliothek](https://github.com/BSI-Bund/Stand-der-Technik-Bibliothek)
