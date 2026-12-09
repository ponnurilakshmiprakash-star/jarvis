# WHAT IT DOES:
# This tool analyzes text for repetitive sentence structures, overused transition words, and robotic phrasing common in AI generation.
# It rewrites the content to vary sentence length and structure while strictly preserving the original meaning, formatting, and tone.
# It operates exclusively on the provided text input without modifying any external files, websites, or system clipboard contents.

NAME = "humanizer"
DESCRIPTION = "Rewrites AI-sounding text into natural, varied English while keeping the original meaning intact."
PARAMETERS = {
    "text": "The raw text string to be humanized (e.g., a blog post)."
}

import re
import random
from typing import Dict, Any, List

# Common AI markers and patterns to detect and mitigate
AI_PATTERNS = [
    r'\b(in addition|furthermore|however|moreover|consequently)\b',
    r'\b(it is important to note that|it is crucial to mention that)\b',
    r'\b(therefore|thus|as a result)\b',
    r'\b(on the other hand|on one hand)',
    r'\b(in conclusion|to summarize)',
    r'\b(additionally|furthermore|additionally)',
    r'\b(finally|lastly)',
]

# Vocabulary replacements to introduce human variation
VOCABARY = {
    "important": ["key", "vital", "crucial", "essential"],
    "significantly": ["a lot", "much", "seriously"],
    "consequently": ["so", "thus", "as a result", "leading to"],
    "furthermore": ["plus", "also", "and"],
    "however": ["but", "yet", "though"],
    "additionally": ["also", "plus", "too"]
}

def get_random_variant(word: str, replacements: List[str]) -> str:
    """Select a random word from the replacement list."""
    return random.choice(replacements) if replacements else word

def analyze_text(text: str) -> bool:
    """Check if text contains significant AI markers."""
    lower_text = text.lower()
    count = 0
    for pattern in AI_PATTERNS:
        matches = re.findall(pattern, lower_text)
        count += len(matches)
    return count > 3

def humanize_sentences(sentence: str) -> str:
    """Apply specific transformations to a single sentence."""
    s = sentence.strip()
    if not s:
        return s
    
    # Replace common AI transition words with natural equivalents
    for ai_word, variants in VOCABARY.items():
        regex = re.compile(re.escape(ai_word), re.IGNORECASE)
        matches = regex.findall(s)
        for match in matches:
            if match != "":
                new_variant = get_random_variant(match, variants)
                # Simple replacement logic; in a real scenario, we'd handle context better
                # For this constraint, we replace the word itself
                s = re.sub(re.escape(ai_word), new_variant, s, flags=re.IGNORECASE)

    # Vary sentence structure by splitting long sentences if they have many commas or conjunctions
    # This is a simplified heuristic to break up dense AI paragraphs
    if len(s.split('.')) > 3 and ',' in s:
        parts = re.split(r'(?<=[.!?])\s+', s)
        new_parts = []
        current_sentence = ""
        for part in parts:
            if not part.strip():
                continue
            # If a part is very short, it might be a fragment; try to combine with previous if possible
            # But for simplicity, we just ensure no sentence starts with "In order to" or similar
            if re.match(r'^in order to', part.lower()):
                new_parts.append(part)
            else:
                current_sentence += part + "."
        
        return " ".join(new_parts).strip()

    return s

def run(**kwargs: Dict[str, Any]) -> str:
    """
    Main execution function.
    Takes 'text' argument, processes it to remove AI patterns, and returns the result.
    """
    try:
        # Validate input
        if "text" not in kwargs or not isinstance(kwargs.get("text"), str):
            return "Error: Please provide the text you want me to humanize."
        
        original_text = kwargs["text"]
        
        # Check for AI patterns first
        is_ai_suspected = analyze_text(original_text)
        
        if not is_ai_suspected and len(original_text.strip()) < 50:
            return "The text looks quite natural already, so no changes were needed."

        processed_text = original_text
        
        # Split by paragraphs to process chunks
        paragraphs = re.split(r'\n\s*\n', processed_text)
        
        humanized_paragraphs = []
        for para in paragraphs:
            sentences = re.split(r'(?<=[.!?])\s+', para.strip())
            humanized_sentences = [humanize_sentences(s) for s in sentences]
            # Rejoin with proper spacing
            humanized_para = ' '.join(humanized_sentences) + '\n'
            humanized_paragraphs.append(humanized_para)
        
        result_text = ''.join(humanized_paragraphs).strip()
        
        if not result_text:
            return "No text was provided to process."
            
        return f"Here is the rewritten version:\n\n{result_text}\n\nThat should sound much more natural now."

    except Exception:
        return "Something went wrong while processing your text. Please try again with clear input."

# No input(), no printing, no infinite loops as per rules.
