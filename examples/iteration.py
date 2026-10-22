def create_data(n):
    for i in range(n):
        yield i


a = create_data(5)
print(type(a), __name__)
print(a)
print(next(a))
print(next(a))
print(next(a))
print(next(a))
