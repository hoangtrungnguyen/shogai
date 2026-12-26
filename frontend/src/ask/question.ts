/** A question as the server counts it: trimmed, and an emoji or an accented letter is one character. */
export const cleanQuestion = (text: string) => text.normalize("NFC").replace(/\r\n?/g, "\n").trim();

export const questionLength = (text: string) => [...cleanQuestion(text)].length;
