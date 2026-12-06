"""The web room: who is in it, what they said, and how it reaches everyone.

clock.py        what "tonight" means, and when it ends
permissions.py  what each role may do
tokens.py       signed member tokens, stream tickets, device and PIN hashes
broker.py       in-process fan-out of new messages to open streams
service.py      everything that touches the database
"""
