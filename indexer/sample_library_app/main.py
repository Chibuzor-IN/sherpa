# library_system.py

from datetime import datetime
from typing import List

class Person:
    def __init__(self, name: str, email: str):
        self.name = name
        self.email = email

    def __str__(self):
        return f"{self.name} ({self.email})"

class Member(Person):
    def __init__(self, name: str, email: str, member_id: int):
        super().__init__(name, email)
        self.member_id = member_id
        self.borrowed_books: List[Book] = []

    def borrow_book(self, book: 'Book'):
        if book.available:
            book.available = False
            self.borrowed_books.append(book)
            print(f"{self.name} borrowed '{book.title}'.")
        else:
            print(f"Sorry, '{book.title}' is currently unavailable.")

    def return_book(self, book: 'Book'):
        if book in self.borrowed_books:
            book.available = True
            self.borrowed_books.remove(book)
            print(f"{self.name} returned '{book.title}'.")
        else:
            print(f"{self.name} does not have '{book.title}' borrowed.")

class Librarian(Person):
    def __init__(self, name: str, email: str, employee_id: int):
        super().__init__(name, email)
        self.employee_id = employee_id
        self.managed_books: List[Book] = []

    def add_book(self, book: 'Book', library: 'Library'):
        library.add_book(book)
        self.managed_books.append(book)
        print(f"{self.name} added '{book.title}' to the library.")

class Book:
    def __init__(self, title: str, author: str, isbn: str):
        self.title = title
        self.author = author
        self.isbn = isbn
        self.available = True

    def __str__(self):
        status = "Available" if self.available else "Checked out"
        return f"'{self.title}' by {self.author} (ISBN: {self.isbn}) - {status}"

class Library:
    def __init__(self, name: str):
        self.name = name
        self.books: List[Book] = []
        self.members: List[Member] = []
        self.librarians: List[Librarian] = []

    def add_book(self, book: Book):
        self.books.append(book)

    def register_member(self, member: Member):
        self.members.append(member)
        print(f"Member '{member.name}' has been registered.")

    def hire_librarian(self, librarian: Librarian):
        self.librarians.append(librarian)
        print(f"Librarian '{librarian.name}' has been hired.")

# Standalone classes with no direct relationships
class Publisher:
    def __init__(self, name: str, address: str):
        self.name = name
        self.address = address

    def __str__(self):
        return f"{self.name}, located at {self.address}"

class Event:
    def __init__(self, title: str, date: datetime, location: str):
        self.title = title
        self.date = date
        self.location = location

    def __str__(self):
        return f"Event: {self.title} on {self.date.strftime('%Y-%m-%d')} at {self.location}"
