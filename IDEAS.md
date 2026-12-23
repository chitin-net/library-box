# Library Box: the ideas

Imagine the internet goes away. Maybe a storm took it out and it will be back in two weeks. Maybe you live somewhere it never reached. Maybe it's there, but using it isn't safe.

Everyone around you still has a phone. The phones still work. They just have nothing to talk to.

Library Box is something for them to talk to. It's a small computer, an old laptop or a Raspberry Pi, that holds a library and puts up its own Wi-Fi network. Anyone nearby can join and read the books, listen to music or stories, and ask a question in plain words. A small AI model running on the box finds the relevant pages, writes an answer from them, and shows which pages it used. All of that happens on the box.

This page explains where the idea came from, who it's for, and what it would be like to use. The design principles come after that. There's very little here about code. If the code goes nowhere and one of these ideas ends up in somebody else's project, that's a good outcome. Take what you want.

## Where the idea came from

A few things became true at about the same time:

- **A useful library fits on a small drive.** Projects like Kiwix already package Wikipedia, medical references, and practical guides so they can be read with no connection.
- **Open-weight models got small enough** to run on a cheap computer with no graphics card.
- **Nearly everyone carries a screen.** A box doesn't need a display, a keyboard, or an app. It needs a network and a web page.

Put those together and you get a library that can answer questions, in a package you can carry in one hand.

Saving the books is the first job, and good people are already working on it. But a shelf of a million pages doesn't help much when a child has a fever at 2 a.m. and nobody in the house knows which book to open. A shelf needs a librarian.

A language model can do that job. It can also make something up in a confident voice, at the moment when nobody can check it. A person with a working internet connection can look twice. The people this is meant for can't.

So most of the thinking here went into the librarian: how a small, fallible model should behave when it's the only one around to ask.

## Who it's for

The design keeps a rural clinic in mind, because that's the hardest case to get right. A box that behaves well enough to be trusted there should do fine in the others. But it was never meant only for clinics.

**A clinic with an unreliable connection.** Staff and patients look things up in the medical handbooks the clinic already trusts. The box can stand on a desk with a keyboard, or serve phones in the waiting room. When a satellite link comes up for a few minutes, it can send harder questions to a stronger model, if the person asking agreed to that.

**A school without internet.** One box gives a classroom an encyclopedia, lessons, and recorded stories. Students read on whatever phones or tablets they have.

**A village or a shelter.** People share one box for farming questions, clean water, repairs, and first aid. Each person has a private inbox, so asking a question doesn't mean telling the neighbors.

**A house in a long power outage.** The box runs from a battery. It explains how to run the generator safely, keeps the first-aid guide handy, and plays something for the kids. Disaster radio has always been half information, half company.

**Someone who is hiding or fleeing.** They need to know their rights, and they need the question to go no further than the box.

## What it would be like to use

*This is how the box is designed to work. Most of the pieces are built and tested in software, but nobody has yet walked through it on a finished box.*

You see a Wi-Fi network called LibraryBox. The password is printed on a card next to it. You join, and a page opens. There's no app to install.

The page asks what you need: medical, first aid, farming, water and shelter, your rights, or anything else. You can also just browse the books, or tune in to a station that's playing music or reading a story aloud.

Say your daughter has a fever. You make an account, which lives only on this box, and pick the medical form. It asks a few short questions: her age, the main symptom, how long it's been going on, and how bad it is. Those details help the box find the right pages.

You send it and your question joins the line. Medical questions go ahead of the others. On a small machine the written answer may take a minute or more, so it goes to your inbox and you can put the phone down in the meantime.

The answer comes with its sources. You tap one and you're reading the original page, stored on the box. The answer reminds you that this is reference material and not a diagnosis, and that you should find a health worker if you can reach one.

Two other things might happen, and both are on purpose:

- **The library has nothing on it.** The box says so. It doesn't guess.
- **You ask how much medicine to give.** The box shows you the dosing table from the handbook. It won't work out a number for you.

If you typed that she isn't breathing, the box recognizes that before the model sees it. It treats the question as an emergency and turns to the first-aid guide.

## How it might be set up

One person sets up a box, and everyone else just joins. That person might be a nurse, a teacher, a neighbor, or whoever in the family likes computers. They choose what goes on the shelf while they still have a good connection, and then the box can go wherever it's needed.

There are a few ways to arrange it, depending on what's around:

- **One box does everything.** A Raspberry Pi or a laptop holds the library, runs the model, and provides the Wi-Fi.
- **A laptop on a desk.** It has poor Wi-Fi or there are no phones, so people walk up and use its own screen.
- **A laptop plus a cheap router.** The router handles the Wi-Fi and the laptop does the rest.
- **An old machine plus a stronger one.** The old one serves the library to everyone. It passes questions over the local network to a better computer that runs the model.
- **A box with an occasional link.** A satellite dish wakes up on a schedule, or when it's needed, and goes back to sleep to save the battery. Everything still works when the dish never wakes up.
- **A library with no model at all.** On the weakest hardware the books and media alone are worth having.

The rest of this page is about how the box should behave once it's there.

## How the librarian should behave

**1. Cite a source or refuse.**
For medicine and other high-stakes subjects, the model answers from the library or says it found nothing. It never falls back on what it half remembers from training. "I don't have that" is a useful answer. A plausible guess is a dangerous one.

**2. The source has to be on the box.**
A link to a website is worthless when the network is down. Every answer comes with its sources, and each one opens to the original page, stored locally. The reader can always skip the model and read the book.

**3. Say where the answer came from.**
An answer from the library, an answer from a remote model, and an answer from general knowledge are three different things. Label them. Never let the weakest one dress like the strongest.

**4. Never calculate a medical dose.**
If someone asks how much medicine to give, show them the dosing table from the handbook. Don't do the arithmetic for them. This holds for a big cloud model as much as a tiny local one.

**5. Put the rules in code.**
A prompt that asks a model to be careful is a request. The rules that matter belong in ordinary, testable software around the model. A better model can improve the answers. It doesn't get to loosen the rules.

## How the box should behave

**6. One computer should serve the whole room.**
If a phone can join the Wi-Fi and open a web page, it can use the box. There's no app store to reach, so there can't be an app.

**7. Searching is cheap. Generating is slow. Design for that.**
On small hardware the model answers one question at a time, so people wait their turn. Searching the library doesn't have to wait. Medical questions go to the front of the line, and their answers never get cut short to save time.

**8. Some questions should never leave the box.**
If a connection does appear, a harder question can go out to a stronger model, with permission. Questions about personal safety and protection stay local, and the box doesn't even offer to send them. No recorded permission means no.

**9. Treat the internet as weather.**
It may come through for fifteen minutes a day over a satellite dish running on a battery. Use it when it's there. Never make anyone wait for it.

**10. Joy is part of the job.**
Music, stories, films, and games belong on the box, and they matter most to children in a long outage. They just give way when someone needs an answer.

## It has to run on old hardware

The day after, nobody is ordering a GPU. The computer that matters is the one already in the closet, the school storeroom, or the clinic's back office. If this only works on a new workstation, it doesn't work.

**11. Old and small machines are the target.**
Design for the old laptop and the Raspberry Pi first, and let better hardware make it faster. A used laptop is a great candidate: it comes with a battery, a screen, and a keyboard, and there are millions of them sitting in drawers. A lightweight Linux system can keep one useful for years after its original software gave up on it.

**12. Let the library do the heavy lifting.**
A small model doesn't need to know everything if the right page is in front of it. That's what makes modest hardware workable. On an 8 GB Raspberry Pi 5, a small open model measured about 6.5 tokens a second, or a few words a second. That's slow, but you can read along with it. (The model was running by itself in that test. The full system will be slower.)

**13. Lose features before losing the library.**
The box should measure the machine it's on, pick a model that fits, and say so plainly when none does. A computer too weak to run a model should still serve the books, the search, and the music to everyone in the room. It can also hand the questions to a stronger machine nearby. The code has the start of this. A PC needs a processor with AVX2 (roughly 2013 or later for Intel) only if it runs the model itself, and there's a portal-only mode for browsing the archives and media. Neither has been proven on real old hardware yet.

**14. Power is part of the spec.**
In an outage, every watt comes from a battery or a solar panel. A machine that sips power and answers slowly may beat a fast one that's dead by noon.

## What goes on the shelf

The software ships without a media collection, the same way a bookcase does. The person who owns the box decides what goes on it and is responsible for having the right to it.

There's plenty to start with that is in the public domain or openly licensed. Someone should assemble a well-chosen starter shelf: literature, art, handbooks, and lessons, with the license of every item recorded. That work needs librarians, teachers, and nurses more than it needs programmers.

## Where this stands

This is a prototype. Be skeptical of it.

- The software exists and has an automated test suite. It has not yet run end to end on finished hardware.
- It has been tuned against small sample documents, not a full library.
- **It is not ready for medical use.** Nobody should rely on it for care until it has been calibrated on the real library and reviewed by people qualified to judge the answers.

## Questions I'd like help with

- What belongs on the starter shelf, and who should choose?
- How do you test a refusal? A box that refuses too often is useless, and one that refuses too rarely is dangerous.
- How old can the computer be, and how small the model, before the answers stop being worth it?
- How should this work in languages where the good handbooks were never translated?
- How do you update a library that may not see the internet for a year?
- What would it take to turn any old Linux laptop into one of these with a single command?
- What's the oldest machine you can get it running on?

If you have an answer, or you've already built something better, please open an issue. If you'd rather take the idea and run, do that.
