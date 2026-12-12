"""Labels on employer documents that disqualify an event date or code as application evidence."""

# A reviewer still has to identify the deadline. Reject common conflicting dates even on an attempted keep.
OTHER_EVENTS = (
    "start date", "first day at work", "starts on", "contract starts", "interview date", "published on", "date posted",
    "fecha de inicio", "inicio del contrato", "fecha de publicación", "date de début", "prise de poste",
    "date de publication", "arbeitsbeginn", "vertragsbeginn", "eintrittsdatum", "veröffentlicht am",
    "data de início",
    "data de publicação", "data di inizio", "inizio del contratto", "data di pubblicazione",
)

# A document number can also appear twice if the employer asks applicants to use a particular form.
DOCUMENT_NUMBER_LABELS = (
    "form number", "form id", "form reference", "edition number", "print code", "document number",
    "número de formulario", "número del formulario", "código de impresión", "número de documento",
    "numéro du formulaire", "numéro du document", "code d'impression", "numéro d'édition",
    "formularnummer", "dokumentnummer", "drucknummer", "ausgabenummer",
    "número do formulário", "código de impressão", "número do documento", "número da edição",
    "numero del modulo", "numero di documento", "codice di stampa", "numero di edizione",
)
